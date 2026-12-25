// Command export-worker writes data exports: each running export's application
// events, one closed time window at a time, as Parquet files in the customer's
// S3-compatible bucket (docs/data-plane/exports.md). It reads ClickHouse and the
// control plane's export snapshot, and serves the destination test the control
// plane calls before it saves a bucket.
package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"slices"
	"strconv"
	"sync/atomic"
	"time"

	"meteorcloud/dataplane/internal/exporter"
	"meteorcloud/dataplane/internal/natsjs"
	"meteorcloud/dataplane/internal/objstore"
	"meteorcloud/dataplane/internal/observability"
	"meteorcloud/dataplane/internal/outbound"
	"meteorcloud/dataplane/internal/service"
	"meteorcloud/dataplane/internal/storage"
)

const opsDefault = ":8096"

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		os.Exit(service.Healthcheck("EXPORT_WORKER_ADDR", opsDefault))
	}
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "export-worker:", err)
		os.Exit(1)
	}
}

func run() error {
	e := &natsjs.Env{}
	log := observability.NewLogger(os.Stdout, e.String("LOG_FORMAT", "json"), e.String("LOG_LEVEL", "info")).With("service", "export-worker")
	addr := e.String("EXPORT_WORKER_ADDR", opsDefault)
	token := e.Secret("EXPORT_WORKER_TOKEN")
	controlPlane := e.String("CONTROL_PLANE_URL", "http://backend:8000")
	cfg := exporter.Config{
		CloseDelay:        e.Duration("EXPORT_CLOSE_DELAY", 15*time.Minute),
		Concurrency:       e.Int("EXPORT_CONCURRENCY", 2),
		MaxWindowsPerPass: e.Int("EXPORT_MAX_WINDOWS_PER_PASS", 24),
		RowsPerFile:       e.Int64("EXPORT_ROWS_PER_FILE", 1_000_000),
		QueryTimeout:      e.Duration("EXPORT_QUERY_TIMEOUT", 30*time.Minute),
		RetryMin:          e.Duration("EXPORT_RETRY_MIN", time.Minute),
		RetryMax:          e.Duration("EXPORT_RETRY_MAX", time.Hour),
	}
	interval := e.Duration("EXPORT_POLL_INTERVAL", 30*time.Second)
	partMiB := e.Int("EXPORT_PART_SIZE_MIB", 16)
	allowPrivate, err := strconv.ParseBool(e.String("EXPORT_ALLOW_PRIVATE_ENDPOINTS", "false"))
	if err != nil {
		return fmt.Errorf("EXPORT_ALLOW_PRIVATE_ENDPOINTS: %w", err)
	}
	allowCIDRs, err := outbound.ParseCIDRs(e.String("EXPORT_ALLOW_CIDRS", ""))
	if err != nil {
		return fmt.Errorf("EXPORT_ALLOW_CIDRS: %w", err)
	}
	chOpts := storage.ClickHouseOptions{
		URL:      e.String("CLICKHOUSE_URL", "http://clickhouse:8123"),
		Database: e.String("CLICKHOUSE_DB", "meteorcloud"),
		User:     e.String("CLICKHOUSE_USER", "default"),
		Password: e.Secret("CLICKHOUSE_PASSWORD"),
		// Listing a window's streams scans as much as the export itself: same limit.
		QueryTimeout: cfg.QueryTimeout,
	}
	if e.Err != nil {
		return e.Err
	}
	// Same setting as clickhouse-writer: windows older than this may already be gone.
	retention, err := storage.RetentionFromEnv(os.Getenv)
	if err != nil {
		return err
	}
	cfg.RetentionDays = retention.AppDays
	if token == "" {
		return errors.New("EXPORT_WORKER_TOKEN is required (the same value as on the control plane)")
	}
	if partMiB < 5 || partMiB > 512 {
		return errors.New("EXPORT_PART_SIZE_MIB must be between 5 and 512")
	}

	// One guarded client for every bucket: customer endpoints are never private
	// addresses unless the operator allows them.
	bucketHTTP := outbound.Options{AllowPrivate: allowPrivate, AllowCIDRs: allowCIDRs, What: "bucket",
		Setting: "EXPORT_ALLOW_PRIVATE_ENDPOINTS", MaxIdleConnsPerHost: 8}.Client()
	newClient := func(d exporter.Destination) (*objstore.Client, error) {
		// The keys and the customer's data travel over this connection: plain HTTP only
		// to endpoints the operator allowed as private (LAN installs, MinIO in development).
		if u, err := url.Parse(d.EndpointURL); err == nil && u.Scheme == "http" && !allowPrivate &&
			!onlyIn(u.Hostname(), allowCIDRs) {
			return nil, exporter.BucketError(errors.New("the endpoint must use https:// (plain http only for private endpoints the operator allowed)"))
		}
		c, err := objstore.New(objstore.Config{Endpoint: d.EndpointURL, Region: d.Region, Bucket: d.Bucket, Prefix: d.Prefix,
			PathStyle: d.PathStyle, AccessKeyID: d.AccessKeyID, SecretAccessKey: d.SecretAccessKey}, bucketHTTP)
		if err != nil {
			return nil, err
		}
		c.SetPartSize(partMiB << 20)
		return c, nil
	}

	reg := service.NewRegistry()
	metrics := exporter.NewMetrics(reg)
	// Ready once serving: destination tests do not need ClickHouse, and ClickHouse
	// trouble shows as failed windows (meteorcloud_export_windows_total) instead
	// of probes restarting the worker.
	ops := service.Ops(addr, reg, func(context.Context) map[string]error { return nil })
	ops.Handler.(*http.ServeMux).Handle("POST /internal/exports/test-destination", &exporter.TestHandler{
		Token: token, Metrics: metrics,
		NewBucket: func(d exporter.Destination) (exporter.Checker, error) { return newClient(d) },
	})
	// For the control plane's System health page; not used by probes, see above.
	var source atomic.Pointer[storage.ClickHouse]
	ops.Handler.(*http.ServeMux).Handle("GET /status", statusHandler(func(ctx context.Context) error {
		ch := source.Load()
		if ch == nil {
			return errors.New("not connected")
		}
		return ch.Ping(ctx)
	}))
	errs := make(chan error, 1)
	go service.Serve(ops, errs)

	ctx, stop := service.SignalContext()
	defer stop()
	// ClickHouse may start after this service: keep trying. Destination tests work meanwhile.
	var ch *storage.ClickHouse
	err = natsjs.Retry(ctx, log, "clickhouse", func(context.Context) error {
		var err error
		ch, err = storage.OpenClickHouse(ctx, chOpts)
		return err
	})
	if err != nil {
		return err
	}
	defer ch.Close()
	source.Store(ch)

	runner := &exporter.Runner{
		Cfg: cfg, Source: ch, Metrics: metrics, Log: log, Now: time.Now,
		Reporter:  &exporter.ControlPlane{BaseURL: controlPlane, Token: token},
		NewBucket: func(d exporter.Destination) (exporter.Bucket, error) { return newClient(d) },
	}
	log.Info("export-worker started", "addr", addr, "poll_interval", interval.String(), "close_delay", cfg.CloseDelay.String(),
		"allow_private_endpoints", allowPrivate)
	done := make(chan struct{})
	go func() { runner.Run(ctx, interval); close(done) }()
	select {
	case <-ctx.Done():
	case err = <-errs:
		stop()
	}
	<-done
	sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = ops.Shutdown(sctx)
	return err
}

// onlyIn reports whether host (an address or a name) resolves only to addresses in
// cidrs. The dialer checks every address again when it connects.
func onlyIn(host string, cidrs []netip.Prefix) bool {
	if len(cidrs) == 0 || host == "" {
		return false
	}
	ips, err := net.DefaultResolver.LookupNetIP(context.Background(), "ip", host)
	if err != nil || len(ips) == 0 {
		return false
	}
	for _, ip := range ips {
		if !slices.ContainsFunc(cidrs, func(p netip.Prefix) bool { return p.Contains(ip.Unmap()) }) {
			return false
		}
	}
	return true
}

// statusHandler answers 200 while exports can read their data, asking ClickHouse each time.
func statusHandler(ping func(context.Context) error) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Shorter than the control plane waits for the answer.
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		if err := ping(ctx); err != nil {
			http.Error(w, "clickhouse: "+err.Error(), http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusOK)
	})
}
