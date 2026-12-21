package exporter

import "github.com/prometheus/client_golang/prometheus"

// Metrics of the export-worker. Labels are bounded: never an organization or export id.
type Metrics struct {
	windows        *prometheus.CounterVec // result: written|failed|incomplete
	rows           prometheus.Counter
	bytes          prometheus.Counter
	files          prometheus.Counter
	running        prometheus.Gauge
	maxLag         prometheus.Gauge
	snapshotErrors prometheus.Counter
	tests          *prometheus.CounterVec // result: ok|failed
}

// NewMetrics registers the export metrics on reg.
func NewMetrics(reg prometheus.Registerer) *Metrics {
	m := &Metrics{
		windows: prometheus.NewCounterVec(prometheus.CounterOpts{Name: "meteorcloud_export_windows_total",
			Help: "Export windows by result (written: data files and manifest are in the bucket)."}, []string{"result"}),
		rows:  prometheus.NewCounter(prometheus.CounterOpts{Name: "meteorcloud_export_rows_total", Help: "Rows written to export files."}),
		bytes: prometheus.NewCounter(prometheus.CounterOpts{Name: "meteorcloud_export_bytes_total", Help: "Bytes of Parquet written."}),
		files: prometheus.NewCounter(prometheus.CounterOpts{Name: "meteorcloud_export_files_total", Help: "Parquet files written."}),
		running: prometheus.NewGauge(prometheus.GaugeOpts{Name: "meteorcloud_export_running",
			Help: "Exports the worker runs (active or failing)."}),
		maxLag: prometheus.NewGauge(prometheus.GaugeOpts{Name: "meteorcloud_export_max_overdue_seconds",
			Help: "How long the oldest due window of any running export has been waiting (0 when every export is up to date)."}),
		snapshotErrors: prometheus.NewCounter(prometheus.CounterOpts{Name: "meteorcloud_export_snapshot_errors_total",
			Help: "Failed reads of the control plane's export snapshot."}),
		tests: prometheus.NewCounterVec(prometheus.CounterOpts{Name: "meteorcloud_export_destination_tests_total",
			Help: "Destination connection tests by result."}, []string{"result"}),
	}
	reg.MustRegister(m.windows, m.rows, m.bytes, m.files, m.running, m.maxLag, m.snapshotErrors, m.tests)
	// Present from the start, so increase() sees the first incomplete window.
	for _, result := range []string{"written", "failed", "incomplete"} {
		m.windows.WithLabelValues(result)
	}
	return m
}
