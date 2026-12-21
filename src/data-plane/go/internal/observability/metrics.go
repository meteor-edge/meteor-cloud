// Package observability holds Prometheus metrics and structured logging setup.
package observability

import (
	"io"
	"log/slog"
	"net/http"
	"strings"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"

	"meteorcloud/dataplane/internal/storage"
)

// Metrics is every metric the data plane exposes. Labels are bounded: never an
// organization, device, application or stream name.
type Metrics struct {
	Registry *prometheus.Registry

	MessagesReceived  *prometheus.CounterVec // source: http|mqtt
	MessagesRejected  *prometheus.CounterVec // source, reason
	MessagesProcessed *prometheus.CounterVec // result: stored|duplicate|failed
	IngestLatency     prometheus.Histogram
	QueueDepth        prometheus.Gauge
	QueueCapacity     prometheus.Gauge
	StorageWrite      prometheus.Histogram
	StorageErrors     *prometheus.CounterVec // op
	DeadLetters       *prometheus.CounterVec // reason

	LiveConnections   prometheus.Gauge
	LiveSubscriptions prometheus.Gauge
	LiveDelivered     prometheus.Counter
	LiveDropped       *prometheus.CounterVec // reason
	FailedDeliveries  *prometheus.CounterVec // kind: live|command
	AppEvents         *prometheus.CounterVec // result: published|outbox|relayed|failed
	AppOutboxDepth    prometheus.Gauge

	BusConnected   prometheus.Gauge
	BusReconnects  prometheus.Counter
	MQTTAuth       *prometheus.CounterVec // action, result
	CommandsTotal  *prometheus.CounterVec // state
	CommandRetries prometheus.Counter
	DispatcherLag  prometheus.Gauge

	PolicySyncs       *prometheus.CounterVec // result
	PolicyCredentials prometheus.Gauge
	PolicyLastSuccess prometheus.Gauge

	HTTPRequests *prometheus.CounterVec   // route, method, status
	HTTPDuration *prometheus.HistogramVec // route
	RateLimited  prometheus.Counter
	AuthFailures *prometheus.CounterVec // reason

	*RetentionMetrics
}

// RetentionMetrics records the retention job; the data API and, when it owns
// the ClickHouse schema, clickhouse-writer register it.
type RetentionMetrics struct {
	Runs       *prometheus.CounterVec // result
	Rows       *prometheus.CounterVec // class
	Partitions *prometheus.CounterVec // class
	Oldest     *prometheus.GaugeVec   // class
	RollupLag  prometheus.Gauge
	// ExportHeld and ExportDropped: app partitions kept for data exports, and
	// dropped past the grace period before an export wrote them.
	ExportHeld    prometheus.Gauge
	ExportDropped prometheus.Counter
}

// NewRetentionMetrics registers the retention metrics under namespace.
func NewRetentionMetrics(reg prometheus.Registerer, namespace string) *RetentionMetrics {
	m := &RetentionMetrics{
		Runs: prometheus.NewCounterVec(prometheus.CounterOpts{Namespace: namespace, Name: "retention_runs_total",
			Help: "Runs of the hourly retention job."}, []string{"result"}),
		Rows: prometheus.NewCounterVec(prometheus.CounterOpts{Namespace: namespace, Name: "retention_deleted_rows_total",
			Help: "Rows deleted because they were past their retention period."}, []string{"class"}),
		Partitions: prometheus.NewCounterVec(prometheus.CounterOpts{Namespace: namespace, Name: "retention_dropped_partitions_total",
			Help: "Whole ClickHouse partitions dropped by the retention job."}, []string{"class"}),
		Oldest: prometheus.NewGaugeVec(prometheus.GaugeOpts{Namespace: namespace, Name: "retention_oldest_data_age_seconds",
			Help: "Age of the oldest data kept, per retention class (ClickHouse only)."}, []string{"class"}),
		RollupLag: prometheus.NewGauge(prometheus.GaugeOpts{Namespace: namespace, Name: "retention_rollup_lag_seconds",
			Help: "Time since the end of the newest hour summarized into hourly device metrics (ClickHouse only)."}),
		ExportHeld: prometheus.NewGauge(prometheus.GaugeOpts{Namespace: namespace, Name: "retention_export_held_partitions",
			Help: "Expired app partitions kept because data exports have not written them yet."}),
		ExportDropped: prometheus.NewCounter(prometheus.CounterOpts{Namespace: namespace, Name: "retention_export_dropped_partitions_total",
			Help: "App partitions dropped after the export grace period although a data export had not written them."}),
	}
	reg.MustRegister(m.Runs, m.Rows, m.Partitions, m.Oldest, m.RollupLag, m.ExportHeld, m.ExportDropped)
	return m
}

const ns = "meteorcloud_dataplane"

// NewMetrics registers all metrics on a fresh registry.
func NewMetrics() *Metrics {
	reg := prometheus.NewRegistry()
	reg.MustRegister(collectors.NewGoCollector(), collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}))
	f := func(c prometheus.Collector) { reg.MustRegister(c) }
	counter := func(name, help string) prometheus.Counter {
		c := prometheus.NewCounter(prometheus.CounterOpts{Namespace: ns, Name: name, Help: help})
		f(c)
		return c
	}
	counterVec := func(name, help string, labels ...string) *prometheus.CounterVec {
		c := prometheus.NewCounterVec(prometheus.CounterOpts{Namespace: ns, Name: name, Help: help}, labels)
		f(c)
		return c
	}
	gauge := func(name, help string) prometheus.Gauge {
		g := prometheus.NewGauge(prometheus.GaugeOpts{Namespace: ns, Name: name, Help: help})
		f(g)
		return g
	}
	hist := func(name, help string, buckets []float64) prometheus.Histogram {
		h := prometheus.NewHistogram(prometheus.HistogramOpts{Namespace: ns, Name: name, Help: help, Buckets: buckets})
		f(h)
		return h
	}
	latency := []float64{.001, .0025, .005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10}
	m := &Metrics{
		Registry:          reg,
		MessagesReceived:  counterVec("messages_received_total", "Messages received, by source.", "source"),
		MessagesRejected:  counterVec("messages_rejected_total", "Messages rejected before storage.", "source", "reason"),
		MessagesProcessed: counterVec("messages_processed_total", "Messages that left the pipeline.", "result"),
		IngestLatency:     hist("ingest_latency_seconds", "Time from receipt to durable storage.", latency),
		QueueDepth:        gauge("ingest_queue_depth", "Messages waiting for storage."),
		QueueCapacity:     gauge("ingest_queue_capacity", "Size of the bounded ingestion queue."),
		StorageWrite:      hist("storage_write_seconds", "Duration of one storage batch write.", latency),
		StorageErrors:     counterVec("storage_errors_total", "Storage operations that failed.", "op"),
		DeadLetters:       counterVec("dead_letters_total", "Messages written to the dead-letter table.", "reason"),
		LiveConnections:   gauge("live_connections", "Open application streaming connections."),
		LiveSubscriptions: gauge("live_subscriptions", "Active live subscriptions."),
		LiveDelivered:     counter("live_delivered_total", "Events delivered to live subscribers."),
		LiveDropped:       counterVec("live_dropped_connections_total", "Streaming connections closed by the server.", "reason"),
		FailedDeliveries:  counterVec("failed_deliveries_total", "Events or commands that could not be handed to the transport.", "kind"),
		AppEvents:         counterVec("app_events_jetstream_total", "App events from devices put on JetStream for the rule engine, by result.", "result"),
		AppOutboxDepth:    gauge("app_events_outbox", "App events waiting in the outbox for NATS."),
		BusConnected:      gauge("bus_connected", "1 while the message transport is connected."),
		BusReconnects:     counter("bus_reconnects_total", "Reconnections to the message transport."),
		MQTTAuth:          counterVec("mqtt_tokens_total", "Short-lived MQTT tokens issued to applications.", "action", "result"),
		CommandsTotal:     counterVec("commands_total", "Commands by state reached.", "state"),
		CommandRetries:    counter("command_redeliveries_total", "Commands dispatched again because they were not acknowledged."),
		DispatcherLag:     gauge("command_dispatcher_lag_seconds", "Age of the oldest due command the dispatcher picked up."),
		PolicySyncs:       counterVec("policy_syncs_total", "Policy snapshot syncs.", "result"),
		PolicyCredentials: gauge("policy_credentials", "Credentials in the loaded policy snapshot."),
		PolicyLastSuccess: gauge("policy_last_success_timestamp_seconds", "Unix time of the last successful policy sync."),
		HTTPRequests:      counterVec("http_requests_total", "HTTP requests.", "route", "method", "status"),
		RateLimited:       counter("rate_limited_total", "Requests rejected by the per-credential rate limit."),
		AuthFailures:      counterVec("auth_failures_total", "Rejected credentials.", "reason"),
	}
	m.RetentionMetrics = NewRetentionMetrics(reg, ns)
	m.HTTPDuration = prometheus.NewHistogramVec(prometheus.HistogramOpts{Namespace: ns, Name: "http_request_duration_seconds",
		Help: "HTTP request duration.", Buckets: latency}, []string{"route"})
	f(m.HTTPDuration)
	return m
}

// Handler serves the registry in the Prometheus text format.
func (m *Metrics) Handler() http.Handler {
	return promhttp.HandlerFor(m.Registry, promhttp.HandlerOpts{})
}

// RetentionRun implements storage.RetentionObserver.
func (m *RetentionMetrics) RetentionRun(res storage.ExpireResult, err error, now time.Time) {
	for _, e := range res.Removed {
		m.Rows.WithLabelValues(string(e.Class)).Add(float64(e.Rows))
		if e.Partitions > 0 {
			m.Partitions.WithLabelValues(string(e.Class)).Add(float64(e.Partitions))
		}
	}
	for class, oldest := range res.Oldest {
		m.Oldest.WithLabelValues(string(class)).Set(now.Sub(oldest).Seconds())
	}
	if !res.RolledUntil.IsZero() {
		m.RollupLag.Set(now.Sub(res.RolledUntil).Seconds())
	}
	m.ExportDropped.Add(float64(res.DroppedUnexported))
	if err != nil {
		m.Runs.WithLabelValues("error").Inc()
		return
	}
	m.ExportHeld.Set(float64(res.HeldForExport))
	m.Runs.WithLabelValues("ok").Inc()
}

// AppEventsForwarded implements appevents.Observer.
func (m *Metrics) AppEventsForwarded(result string, n int) {
	m.AppEvents.WithLabelValues(result).Add(float64(n))
}

// AppEventsOutbox implements appevents.Observer.
func (m *Metrics) AppEventsOutbox(depth int64) { m.AppOutboxDepth.Set(float64(depth)) }

// PolicySync implements identity.SyncObserver.
func (m *Metrics) PolicySync(ok bool, credentials int) {
	if !ok {
		m.PolicySyncs.WithLabelValues("error").Inc()
		return
	}
	m.PolicySyncs.WithLabelValues("ok").Inc()
	m.PolicyLastSuccess.SetToCurrentTime()
	if credentials >= 0 {
		m.PolicyCredentials.Set(float64(credentials))
	}
}

// NewLogger builds the process logger. JSON by default; tokens and payloads are never
// passed to it by this service.
func NewLogger(w io.Writer, format, level string) *slog.Logger {
	var lvl slog.Level
	switch strings.ToLower(level) {
	case "debug":
		lvl = slog.LevelDebug
	case "warn", "warning":
		lvl = slog.LevelWarn
	case "error":
		lvl = slog.LevelError
	default:
		lvl = slog.LevelInfo
	}
	opts := &slog.HandlerOptions{Level: lvl}
	if strings.ToLower(format) == "console" || strings.ToLower(format) == "text" {
		return slog.New(slog.NewTextHandler(w, opts))
	}
	return slog.New(slog.NewJSONHandler(w, opts))
}
