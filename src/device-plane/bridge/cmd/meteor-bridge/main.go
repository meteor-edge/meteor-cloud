// Command meteor-bridge reads the device's local broker, maps every protocol
// to thing messages (meteor.thing/v1), keeps them on disk and sends them to
// MeteorCloud's data API. It runs as the MeteorHub app "meteor-bridge"; the
// agent gives it its application token (METEORCLOUD_* variables).
//
// Settings (environment):
//
//	BRIDGE_MQTT_URL            local broker, default mqtt://mosquitto:1883
//	BRIDGE_MQTT_USERNAME       its login (MeteorHub generates it)
//	BRIDGE_MQTT_PASSWORD
//	BRIDGE_PROFILES            comma-separated: thingsboard-gateway, generic-json, ...
//	BRIDGE_<PROFILE>_<NAME>    profile settings, e.g. BRIDGE_THINGSBOARD_GATEWAY_PROTOCOL=modbus
//	BRIDGE_SPOOL_DIR           default /var/lib/meteor-bridge
//	BRIDGE_SPOOL_MAX_MB        default 512
//	BRIDGE_HEALTH_ADDR         default :8080 (/healthz, /status)
//	BRIDGE_STATUS_SECONDS      bridge.status interval, default 60 (0 = off)
//	METEORCLOUD_ENDPOINT, METEORCLOUD_TOKEN_FILE, METEORCLOUD_DEVICE_ID   set by the agent
//	METEORCLOUD_CA_FILE, METEORCLOUD_ALLOW_INSECURE (http:// to a public address)
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"meteorcloud/bridge/internal/bridge"
	"meteorcloud/bridge/internal/local"
	"meteorcloud/bridge/internal/profile"
	"meteorcloud/bridge/internal/spool"
	"meteorcloud/bridge/internal/uplink"
)

var version = "dev"

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		os.Exit(healthcheck())
	}
	if len(os.Args) > 1 && os.Args[1] == "version" {
		fmt.Println(version)
		return
	}
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(log); err != nil {
		log.Error("meteor-bridge stopped", "err", err)
		os.Exit(1)
	}
}

func env(name, def string) string {
	if v := strings.TrimSpace(os.Getenv(name)); v != "" {
		return v
	}
	return def
}

// profileSettings collects BRIDGE_<PROFILE>_* for one profile.
func profileSettings(name string) profile.Settings {
	prefix := "BRIDGE_" + strings.ToUpper(strings.ReplaceAll(name, "-", "_")) + "_"
	out := profile.Settings{}
	for _, kv := range os.Environ() {
		k, v, _ := strings.Cut(kv, "=")
		if rest, ok := strings.CutPrefix(k, prefix); ok {
			out[rest] = v
		}
	}
	return out
}

func run(log *slog.Logger) error {
	var profiles []profile.Profile
	for _, name := range strings.Split(env("BRIDGE_PROFILES", ""), ",") {
		if name = strings.TrimSpace(name); name == "" {
			continue
		}
		p, err := profile.Build(name, profileSettings(name))
		if errors.Is(err, profile.ErrUnknown) {
			// The control plane lists every catalog app's profile; an older bridge may not
			// have the newest ones, and must still forward the apps it knows.
			log.Warn("profile not in this bridge version, skipped", "profile", name)
			continue
		}
		if err != nil {
			return err
		}
		profiles = append(profiles, p)
	}
	if len(profiles) == 0 {
		return fmt.Errorf("BRIDGE_PROFILES is empty (known: %s)", strings.Join(profile.Names(), ", "))
	}
	maxMB, err := strconv.Atoi(env("BRIDGE_SPOOL_MAX_MB", "512"))
	if err != nil || maxMB < 1 {
		return fmt.Errorf("BRIDGE_SPOOL_MAX_MB must be a positive number")
	}
	dir := env("BRIDGE_SPOOL_DIR", "/var/lib/meteor-bridge")
	client, err := uplink.New(os.Getenv("METEORCLOUD_ENDPOINT"), os.Getenv("METEORCLOUD_TOKEN"),
		env("METEORCLOUD_TOKEN_FILE", "/run/secrets/meteorcloud-token"), os.Getenv("METEORCLOUD_CA_FILE"), 30*time.Second,
		strings.EqualFold(os.Getenv("METEORCLOUD_ALLOW_INSECURE"), "true"))
	if err != nil {
		return err
	}
	// The spool belongs to one endpoint and device: readings kept on a volume that
	// is reused for another one must not go out with that one's token.
	// The client is built first, so a missing or bad endpoint stops here, before
	// the spool is looked at. Without a device id the spool is not claimed.
	owner := ""
	if dev := strings.TrimSpace(os.Getenv("METEORCLOUD_DEVICE_ID")); dev != "" {
		owner = client.Owner() + "|" + dev
	}
	sp, err := spool.Open(filepath.Join(dir, "spool"), spool.Options{MaxBytes: int64(maxMB) << 20, Owner: owner})
	if err != nil {
		return fmt.Errorf("spool: %w", err)
	}
	defer sp.Close()
	if sp.SetAside != "" {
		log.Warn("the spool on this volume was kept for another endpoint or device; it was set aside, not sent", "kept_in", sp.SetAside)
	}
	b := &bridge.Bridge{Profiles: profiles, Spool: sp, Sender: client, Log: log, DeadLetterDir: dir,
		DeviceID: os.Getenv("METEORCLOUD_DEVICE_ID")}
	for _, f := range b.Filters() {
		if err := profile.ValidFilter(f); err != nil {
			return err
		}
	}
	reader, err := local.New(local.Settings{
		URL:          env("BRIDGE_MQTT_URL", "mqtt://mosquitto:1883"),
		Username:     os.Getenv("BRIDGE_MQTT_USERNAME"),
		Password:     os.Getenv("BRIDGE_MQTT_PASSWORD"),
		ClientID:     env("BRIDGE_MQTT_CLIENT_ID", "meteor-bridge"),
		Filters:      b.Filters(),
		StateTopics:  b.StateTopics(),
		OnSessionEnd: func(at time.Time) { b.SessionEnded(at, local.AckWindow) },
	}, b.Delivery, log)
	if err != nil {
		return err
	}
	b.Publish = reader.Publish

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	// The spool is closed (deferred above) only after the reader has sent its
	// last acknowledgements and the uploader has stopped.
	var workers sync.WaitGroup
	defer workers.Wait()
	workers.Add(2)
	go func() { defer workers.Done(); reader.Run(ctx) }()
	go func() { defer workers.Done(); b.Run(ctx) }()
	go statusLoop(ctx, b, reader, client, log)

	mux := http.NewServeMux()
	started := time.Now()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		// Healthy while the local broker is reachable; a cloud outage is not a
		// reason to restart (the spool covers it). Give it a minute after start.
		if reader.Connected() || time.Since(started) < time.Minute || time.Since(reader.LastConnected()) < time.Minute {
			_, _ = w.Write([]byte("ok\n"))
			return
		}
		http.Error(w, "local broker unreachable", http.StatusServiceUnavailable)
	})
	mux.HandleFunc("/status", func(w http.ResponseWriter, _ *http.Request) {
		s := b.Snapshot()
		s.LocalBrokerUp = reader.Connected()
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(s)
	})
	srv := &http.Server{Addr: env("BRIDGE_HEALTH_ADDR", ":8080"), Handler: mux, ReadHeaderTimeout: 5 * time.Second}
	go func() {
		<-ctx.Done()
		sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = srv.Shutdown(sctx)
	}()
	log.Info("meteor-bridge started", "version", version, "topics", b.Filters())
	if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
		stop() // the workers end with ctx
		return err
	}
	return nil
}

func statusLoop(ctx context.Context, b *bridge.Bridge, r *local.Reader, c *uplink.Client, log *slog.Logger) {
	secs, _ := strconv.Atoi(env("BRIDGE_STATUS_SECONDS", "60"))
	if secs <= 0 {
		return
	}
	t := time.NewTicker(time.Duration(secs) * time.Second)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			sctx, cancel := context.WithTimeout(ctx, 10*time.Second)
			if _, err := c.Send(sctx, []json.RawMessage{b.StatusMessage(r.Connected())}); err != nil {
				log.Debug("status not sent", "err", err)
			}
			cancel()
		}
	}
}

// healthcheck is the container's HEALTHCHECK (the image has no curl).
func healthcheck() int {
	addr := env("BRIDGE_HEALTH_ADDR", ":8080")
	if strings.HasPrefix(addr, ":") {
		addr = "127.0.0.1" + addr
	}
	c := http.Client{Timeout: 3 * time.Second}
	resp, err := c.Get("http://" + addr + "/healthz")
	if err != nil {
		return 1
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 1
	}
	return 0
}
