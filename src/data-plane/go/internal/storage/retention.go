package storage

import (
	"context"
	"fmt"
	"log/slog"
	"strconv"
	"strings"
	"time"
)

// Retention: how long each kind of stored data is kept.
//
// Every stream belongs to one retention class, and each class has its own period
// in days (0 keeps it forever). The data API and clickhouse-writer run Expire
// once an hour (RunRetention) with the same settings; nothing else deletes
// stored events. With ClickHouse a run first summarizes finished hours of
// device_metrics into device_metrics_1h (clickhouse_rollup.go), then deletes. An
// export of what is about to go (for example to object storage) would run right
// before the delete.

// RetentionClass groups data that is kept for the same time.
type RetentionClass string

const (
	// ClassMetrics is the typed per-minute metrics table (ClickHouse device_metrics).
	ClassMetrics RetentionClass = "metrics"
	// ClassMetrics1h is the hourly summaries of device_metrics (ClickHouse
	// device_metrics_1h), kept much longer than the per-minute rows.
	ClassMetrics1h RetentionClass = "metrics_1h"
	// ClassMetricSnapshots is the agent's metrics JSON in the events table. With
	// ClickHouse the values also live in device_metrics, so the JSON is kept
	// shorter; stores without device_metrics keep it as long as ClassMetrics.
	ClassMetricSnapshots RetentionClass = "metric_snapshots"
	// ClassDeviceLogs is journal warnings from devices (can be noisy).
	ClassDeviceLogs RetentionClass = "device_logs"
	// ClassHistory is what happened to devices and deployments: online/offline,
	// app lifecycle, deployment status and workload health. Written on change only.
	ClassHistory RetentionClass = "history"
	// ClassApp is every other stream: what customer applications send, and their
	// connect/disconnect (meteor.lifecycle).
	ClassApp RetentionClass = "app"
)

// DeviceLogsStream holds journal warnings from devices (deviceingest.StreamLogs).
const DeviceLogsStream = "meteor.device.logs"

// retentionClasses is every class, in the order results are reported.
var retentionClasses = []RetentionClass{ClassMetrics, ClassMetrics1h, ClassMetricSnapshots, ClassDeviceLogs, ClassHistory, ClassApp}

// eventClasses maps streams to their class, in a fixed order so the ClickHouse
// column default built from it never changes between runs. A stream that is not
// listed is ClassApp. A change applies to rows inserted from then on.
var eventClasses = []struct {
	class   RetentionClass
	streams []string
}{
	{ClassMetricSnapshots, []string{DeviceMetricsStream}},
	{ClassDeviceLogs, []string{DeviceLogsStream}},
	{ClassHistory, []string{DeviceStatusStream, DeviceEventsStream, DeploymentsStream, SoftwareStream}},
}

// StreamClass returns the retention class of an event stream.
func StreamClass(stream string) RetentionClass {
	for _, c := range eventClasses {
		for _, s := range c.streams {
			if s == stream {
				return c.class
			}
		}
	}
	return ClassApp
}

// Retention is the period of every class in days. 0 keeps a class forever.
type Retention struct {
	MetricsDays         int
	Metrics1hDays       int
	MetricSnapshotsDays int
	DeviceLogsDays      int
	HistoryDays         int
	AppDays             int
	// ExportGraceDays is how long past AppDays app events wait for data exports
	// that have not written them yet (DATAPLANE_EXPORT_DELETE_GRACE_DAYS).
	ExportGraceDays int
}

// DefaultRetention is what a fresh install keeps (docs/data-plane/operations.md).
func DefaultRetention() Retention {
	return Retention{MetricsDays: 30, Metrics1hDays: 730, MetricSnapshotsDays: 7, DeviceLogsDays: 30, HistoryDays: 365, AppDays: 90, ExportGraceDays: 7}
}

// Days returns the period of a class.
func (r Retention) Days(c RetentionClass) int {
	switch c {
	case ClassMetrics:
		return r.MetricsDays
	case ClassMetrics1h:
		return r.Metrics1hDays
	case ClassMetricSnapshots:
		return r.MetricSnapshotsDays
	case ClassDeviceLogs:
		return r.DeviceLogsDays
	case ClassHistory:
		return r.HistoryDays
	default:
		return r.AppDays
	}
}

// RetentionFromEnv reads DATAPLANE_RETENTION_*_DAYS; unset settings keep their
// defaults. The old single DATAPLANE_RETENTION_DAYS is refused so an operator
// does not silently lose a setting.
func RetentionFromEnv(getenv func(string) string) (Retention, error) {
	if getenv("DATAPLANE_RETENTION_DAYS") != "" {
		return Retention{}, fmt.Errorf("DATAPLANE_RETENTION_DAYS was replaced by one setting per kind of data " +
			"(DATAPLANE_RETENTION_METRICS_DAYS and others, docs/data-plane/operations.md#data-retention); unset it")
	}
	r := DefaultRetention()
	for _, s := range []struct {
		dst *int
		key string
	}{
		{&r.MetricsDays, "DATAPLANE_RETENTION_METRICS_DAYS"},
		{&r.Metrics1hDays, "DATAPLANE_RETENTION_METRICS_1H_DAYS"},
		{&r.MetricSnapshotsDays, "DATAPLANE_RETENTION_METRIC_SNAPSHOTS_DAYS"},
		{&r.DeviceLogsDays, "DATAPLANE_RETENTION_DEVICE_LOGS_DAYS"},
		{&r.HistoryDays, "DATAPLANE_RETENTION_HISTORY_DAYS"},
		{&r.AppDays, "DATAPLANE_RETENTION_APP_DAYS"},
		{&r.ExportGraceDays, "DATAPLANE_EXPORT_DELETE_GRACE_DAYS"},
	} {
		v := strings.TrimSpace(getenv(s.key))
		if v == "" {
			continue
		}
		n, err := strconv.Atoi(v)
		if err != nil || n < 0 {
			meaning := "keep forever"
			if s.dst == &r.ExportGraceDays {
				meaning = "no extra time for unexported data"
			}
			return Retention{}, fmt.Errorf("%s must be 0 (%s) or a number of days, not %q", s.key, meaning, v)
		}
		*s.dst = n
	}
	return r, nil
}

// cutoff returns the time before which a class is expired, or false when the
// class is kept forever.
func (r Retention) cutoff(c RetentionClass, now time.Time) (time.Time, bool) {
	days := r.Days(c)
	if days <= 0 {
		return time.Time{}, false
	}
	return now.Add(-time.Duration(days) * 24 * time.Hour), true
}

// Expired is what one Expire run removed from one table for one class.
type Expired struct {
	Class      RetentionClass
	Table      string
	Partitions int   // whole partitions dropped (ClickHouse)
	Rows       int64 // rows removed
}

// ExpireResult is the outcome of one Expire run.
type ExpireResult struct {
	Removed []Expired
	// Oldest is the start of the oldest data kept per class, when the store can
	// tell cheaply (ClickHouse: from partition names). Empty otherwise.
	Oldest map[RetentionClass]time.Time
	// RolledUntil is the end of the newest hour summarized into hourly metrics
	// (ClickHouse). Zero for stores without them.
	RolledUntil time.Time
	// HeldForExport counts expired app partitions kept because data exports
	// have not written them yet; DroppedUnexported those dropped anyway after
	// the grace period (ClickHouse).
	HeldForExport, DroppedUnexported int
}

// Expirer deletes stored data past its retention period.
type Expirer interface {
	Expire(ctx context.Context, r Retention, now time.Time) (ExpireResult, error)
}

// String lists what was removed, for logs.
func (e ExpireResult) String() string {
	parts := make([]string, 0, len(e.Removed))
	for _, x := range e.Removed {
		parts = append(parts, fmt.Sprintf("%s/%s: %d rows, %d partitions", x.Table, x.Class, x.Rows, x.Partitions))
	}
	return strings.Join(parts, "; ")
}

// expireEvents is the per-class delete of stores without partitions or a
// metrics table (the metrics JSON is the only copy there, so it is kept as long
// as metrics). deleteBatch removes some rows older than before, either in
// streams (in=true) or outside them (in=false), and says whether more may be left.
func expireEvents(ctx context.Context, r Retention, now time.Time,
	deleteBatch func(ctx context.Context, streams []string, in bool, before time.Time) (n int64, more bool, err error)) (ExpireResult, error) {
	r.MetricSnapshotsDays = r.MetricsDays
	var res ExpireResult
	var listed []string
	for _, c := range eventClasses {
		listed = append(listed, c.streams...)
	}
	expire := func(class RetentionClass, streams []string, in bool) error {
		before, ok := r.cutoff(class, now)
		if !ok {
			return nil
		}
		var total int64
		for more := true; more && ctx.Err() == nil; {
			n, m, err := deleteBatch(ctx, streams, in, before)
			if err != nil {
				return fmt.Errorf("expire %s: %w", class, err)
			}
			total, more = total+n, m
		}
		if total > 0 {
			res.Removed = append(res.Removed, Expired{Class: class, Table: "events", Rows: total})
		}
		return nil
	}
	for _, c := range eventClasses {
		if err := expire(c.class, c.streams, true); err != nil {
			return res, err
		}
	}
	if err := expire(ClassApp, listed, false); err != nil {
		return res, err
	}
	return res, ctx.Err()
}

// RetentionObserver records each run (Prometheus in the data API).
type RetentionObserver interface {
	RetentionRun(res ExpireResult, err error, now time.Time)
}

// RunRetention expires data every interval until ctx ends. The first run waits a
// minute so startup is not slowed down.
func RunRetention(ctx context.Context, e Expirer, r Retention, every time.Duration, obs RetentionObserver, log *slog.Logger) {
	wait := time.Minute
	for {
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		wait = every
		now := time.Now().UTC()
		rctx, cancel := context.WithTimeout(ctx, every)
		res, err := e.Expire(rctx, r, now)
		cancel()
		if obs != nil {
			obs.RetentionRun(res, err, now)
		}
		switch {
		case err != nil && ctx.Err() == nil:
			log.Warn("retention run failed", "error", err.Error(), "removed", res.String())
		case len(res.Removed) > 0:
			log.Info("retention removed old data", "removed", res.String())
		}
		if res.DroppedUnexported > 0 {
			log.Warn("retention dropped app data that data exports had not written (grace period over)",
				"partitions", res.DroppedUnexported)
		}
	}
}
