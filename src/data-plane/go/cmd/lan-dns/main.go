// Command lan-dns is the authoritative DNS server of the devices' LAN lookup
// names (<public id>.<LAN_DNS_ZONE> -> the device's private LAN address). See
// docs/fleet/connectivity.md. The zone comes from the control plane; this
// server only needs the internal token to read it.
package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"time"

	"meteorcloud/dataplane/internal/landns"
	"meteorcloud/dataplane/internal/natsjs"
	"meteorcloud/dataplane/internal/observability"
	"meteorcloud/dataplane/internal/service"
)

const opsDefault = ":8097"

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		os.Exit(service.Healthcheck("LAN_DNS_OPS_ADDR", opsDefault))
	}
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "lan-dns:", err)
		os.Exit(1)
	}
}

func run() error {
	e := &natsjs.Env{}
	log := observability.NewLogger(os.Stdout, e.String("LOG_FORMAT", "json"), e.String("LOG_LEVEL", "info")).With("service", "lan-dns")
	addr := e.String("LAN_DNS_ADDR", ":8053")
	opsAddr := e.String("LAN_DNS_OPS_ADDR", opsDefault)
	controlPlane := e.String("CONTROL_PLANE_URL", "")
	token := e.Secret("DATA_PLANE_INTERNAL_TOKEN")
	interval := e.Duration("LAN_DNS_INTERVAL", 30*time.Second)
	ttl := e.Duration("LAN_DNS_TTL", time.Minute)
	ns := e.List("LAN_DNS_NAMESERVERS", nil)
	perSecond := e.Int("LAN_DNS_RATE_PER_SOURCE", 50)
	maxTCP := e.Int("LAN_DNS_MAX_TCP", 256)
	maxStale := e.Duration("LAN_DNS_MAX_STALE", time.Hour)
	if e.Err != nil {
		return e.Err
	}
	if controlPlane == "" || token == "" {
		return errors.New("CONTROL_PLANE_URL and DATA_PLANE_INTERNAL_TOKEN are required")
	}
	if ttl < time.Second || ttl > time.Hour {
		return errors.New("LAN_DNS_TTL must be between 1s and 1h")
	}
	if interval < time.Second {
		return errors.New("LAN_DNS_INTERVAL must be at least 1s")
	}
	if maxStale < 2*interval {
		return errors.New("LAN_DNS_MAX_STALE must be at least twice LAN_DNS_INTERVAL")
	}

	ctx, stop := service.SignalContext()
	defer stop()
	srv := &landns.Server{NS: ns, TTL: uint32(ttl.Seconds()), MaxTCP: maxTCP, MaxStale: maxStale,
		Limit: &landns.Limiter{PerSecond: float64(perSecond), Burst: 2 * perSecond, MaxSources: 100_000}}
	src := &landns.HTTPSource{URL: controlPlane, Token: token, Client: &http.Client{Timeout: 30 * time.Second}}
	go landns.Sync(ctx, srv, src, interval, log)

	reg := service.NewRegistry()
	ops := service.Ops(opsAddr, reg, func(context.Context) map[string]error {
		return map[string]error{"lan_names": srv.Ready()}
	})
	errs := make(chan error, 3)
	go service.Serve(ops, errs)

	pc, err := net.ListenPacket("udp", addr)
	if err != nil {
		return err
	}
	l, err := net.Listen("tcp", addr)
	if err != nil {
		return err
	}
	go func() { errs <- srv.ServeUDP(ctx, pc, log) }()
	go func() { errs <- srv.ServeTCP(ctx, l, log) }()
	log.Info("lan-dns started", "addr", addr, "ops_addr", opsAddr)

	select {
	case <-ctx.Done():
		return nil
	case err := <-errs:
		if ctx.Err() != nil {
			return nil
		}
		return err
	}
}
