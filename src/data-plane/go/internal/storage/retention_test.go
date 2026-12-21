package storage

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func TestStreamClass(t *testing.T) {
	for stream, want := range map[string]RetentionClass{
		"meteor.device.metrics":  ClassMetricSnapshots,
		"meteor.device.logs":     ClassDeviceLogs,
		"meteor.device.status":   ClassHistory,
		"meteor.device.events":   ClassHistory,
		"meteor.deployments":     ClassHistory,
		"meteor.software":        ClassHistory,
		"meteor.lifecycle":       ClassApp,
		"energy.power":           ClassApp,
		"meteor.device.metricsx": ClassApp,
	} {
		if got := StreamClass(stream); got != want {
			t.Errorf("%s: got %s, want %s", stream, got, want)
		}
	}
	d := DefaultRetention()
	if d.Days(ClassMetrics) != 30 || d.Days(ClassMetrics1h) != 730 || d.Days(ClassMetricSnapshots) != 7 || d.Days(ClassDeviceLogs) != 30 ||
		d.Days(ClassHistory) != 365 || d.Days(ClassApp) != 90 {
		t.Fatalf("defaults changed without updating docs/data-plane/operations.md: %+v", d)
	}
}

// retentionNow is a Friday; cutoffs below are counted from it.
var retentionNow = time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)

func retentionEvents(org string) []*envelope.Event {
	day := func(m time.Month, d int) time.Time { return time.Date(2026, m, d, 10, 0, 0, 0, time.UTC) }
	ev := func(id, stream string, ts time.Time, data string) *envelope.Event {
		e := event(org, id, stream, ts, data)
		e.DeviceID = "dev-1"
		if stream == "energy.power" {
			e.ApplicationID = "app-1" // its numbers go to app_metrics too
		}
		return e
	}
	return []*envelope.Event{
		ev("metrics-new", DeviceMetricsStream, day(12, 10), `{"cpu_percent":1}`),                      // 8 days old
		ev("metrics-mid", DeviceMetricsStream, day(12, 2), `{"cpu_percent":2}`),                       // 16 days
		ev("metrics-old", DeviceMetricsStream, day(11, 5), `{"cpu_percent":3}`),                       // 43 days
		ev("logs-new", DeviceLogsStream, day(12, 1), `{"message":"a"}`),                               // 17 days
		ev("logs-old", DeviceLogsStream, day(11, 5), `{"message":"b"}`),                               // 43 days
		ev("history-old", DeviceStatusStream, day(11, 5), `{"status":"online"}`),                      // 43 days, kept a year
		ev("history-ancient", DeploymentsStream, time.Date(2025, 12, 24, 0, 0, 0, 0, time.UTC), `{}`), // 359 days
		ev("app-new", "energy.power", day(11, 5), `{"power":1}`),                                      // 43 days
		ev("app-old", "energy.power", day(8, 1), `{"power":2}`),                                       // 139 days
		ev("lifecycle-old", "meteor.lifecycle", day(8, 1), `{"transport":"ws"}`),                      // app class
	}
}

func remaining(t *testing.T, s EventStore, org string) []string {
	t.Helper()
	var ids []string
	for _, stream := range []string{DeviceMetricsStream, DeviceLogsStream, DeviceStatusStream, DeploymentsStream, "energy.power", "meteor.lifecycle"} {
		got, _, err := s.QueryEvents(context.Background(), Query{OrganizationID: org, Stream: stream, Limit: 100})
		if err != nil {
			t.Fatal(err)
		}
		for _, ev := range got {
			ids = append(ids, ev.ID)
		}
	}
	sort.Strings(ids)
	return ids
}

// Stores without a metrics table delete row by row; metric snapshots follow the
// metrics period there (30 days), not the 7 days of ClickHouse.
func TestExpireRowStores(t *testing.T) {
	for name, s := range stores(t) {
		if name == "clickhouse" {
			continue // TestClickHouseExpireDropsWholePartitions, in its own database
		}
		t.Run(name, func(t *testing.T) {
			ctx := context.Background()
			org := uuid.NewString()
			if _, err := s.InsertEvents(ctx, retentionEvents(org)); err != nil {
				t.Fatal(err)
			}
			res, err := s.Expire(ctx, DefaultRetention(), retentionNow)
			if err != nil {
				t.Fatal(err)
			}
			want := "[app-new history-ancient history-old logs-new metrics-mid metrics-new]"
			if got := fmt.Sprint(remaining(t, s, org)); got != want {
				t.Fatalf("kept %s, want %s", got, want)
			}
			removed := map[RetentionClass]int64{}
			for _, e := range res.Removed {
				removed[e.Class] += e.Rows
			}
			// Other tests share the database, so counts are at least ours.
			if removed[ClassMetricSnapshots] < 1 || removed[ClassDeviceLogs] < 1 || removed[ClassApp] < 2 {
				t.Fatalf("removed: %+v", res.Removed)
			}
			// 0 keeps a class forever.
			org2 := uuid.NewString()
			if _, err := s.InsertEvents(ctx, retentionEvents(org2)); err != nil {
				t.Fatal(err)
			}
			if _, err := s.Expire(ctx, Retention{}, retentionNow); err != nil {
				t.Fatal(err)
			}
			if got := len(remaining(t, s, org2)); got != len(retentionEvents(org2)) {
				t.Fatalf("retention 0 removed data: %d left", got)
			}
		})
	}
}

func dropClickHouseDB(t *testing.T, o ClickHouseOptions) {
	t.Helper()
	raw, err := newClickHouse(o)
	if err != nil {
		t.Fatal(err)
	}
	defer raw.Close()
	if err := raw.exec(context.Background(), "DROP DATABASE IF EXISTS "+o.Database+" SYNC", nil, nil); err != nil {
		t.Fatal(err)
	}
}

func countRows(t *testing.T, ch *ClickHouse, sql string) int64 {
	t.Helper()
	n, err := ch.queryInt(context.Background(), sql, nil)
	if err != nil {
		t.Fatal(err)
	}
	return n
}

func TestClickHouseRetentionClassColumn(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_class_test", true)
	ctx := context.Background()
	org := uuid.NewString()
	if _, err := ch.InsertEvents(ctx, retentionEvents(org)); err != nil {
		t.Fatal(err)
	}
	// Rows a migration copies get the class from the column default.
	if err := ch.exec(ctx, "INSERT INTO "+ch.database+".events ("+eventColumns+") SELECT "+eventColumns+" FROM "+ch.database+
		".events WHERE organization_id = {org:String}", map[string]string{"org": org}, nil); err != nil {
		t.Fatal(err)
	}
	err := ch.query(ctx, "SELECT stream, retention_class FROM "+ch.database+".events", nil, func(line []byte) error {
		var r struct {
			Stream string `json:"stream"`
			Class  string `json:"retention_class"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		if want := StreamClass(r.Stream); string(want) != r.Class {
			return fmt.Errorf("%s: SQL says %s, Go says %s", r.Stream, r.Class, want)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func TestClickHouseExpireDropsWholePartitions(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_expire_test", true)
	ctx := context.Background()
	org := uuid.NewString()
	if _, err := ch.InsertEvents(ctx, retentionEvents(org)); err != nil {
		t.Fatal(err)
	}
	res, err := ch.Expire(ctx, DefaultRetention(), retentionNow)
	if err != nil {
		t.Fatal(err)
	}
	// Metric snapshots: 7 days. The week of Dec 7 ends after the Dec 11 cutoff and
	// stays; the week of Nov 30 ends Dec 7 and goes, although only 16 days old.
	want := "[app-new history-ancient history-old logs-new metrics-new]"
	if got := fmt.Sprint(remaining(t, ch, org)); got != want {
		t.Fatalf("kept %s, want %s", got, want)
	}
	// device_metrics: 30 days. Dec 10 and Dec 2 stay (cpu_percent and the
	// snapshot row each), Nov 5 goes.
	if n := countRows(t, ch, "SELECT count() AS n FROM "+ch.database+".device_metrics"); n != 4 {
		t.Fatalf("device_metrics rows: %d, want 4", n)
	}
	// app_metrics follows the app class (90 days): app-new's week stays. FINAL:
	// test events carry an old received_at, so the history copy repeats the view's row.
	if n := countRows(t, ch, "SELECT count() AS n FROM "+ch.database+".app_metrics FINAL"); n != 1 {
		t.Fatalf("app_metrics rows: %d, want 1", n)
	}
	got := map[string]Expired{}
	for _, e := range res.Removed {
		got[e.Table+"/"+string(e.Class)] = e
	}
	for key, rows := range map[string]int64{"events/metric_snapshots": 2, "events/device_logs": 1, "events/app": 2, "device_metrics/metrics": 2, "app_metrics/app": 1} {
		if e := got[key]; e.Rows != rows || e.Partitions < 1 {
			t.Fatalf("%s: %+v (all: %+v)", key, e, res.Removed)
		}
	}
	if _, ok := got["events/history"]; ok {
		t.Fatalf("history is kept a year: %+v", res.Removed)
	}
	if o := res.Oldest[ClassHistory]; !o.Equal(time.Date(2025, 12, 22, 0, 0, 0, 0, time.UTC)) {
		t.Fatalf("oldest history week: %v", o)
	}
	// Running again drops nothing more.
	if again, err := ch.Expire(ctx, DefaultRetention(), retentionNow); err != nil || len(again.Removed) != 0 {
		t.Fatalf("second run: %+v %v", again.Removed, err)
	}
	// A shorter period on the next run removes more; 0 keeps everything.
	if _, err := ch.Expire(ctx, Retention{HistoryDays: 30}, retentionNow); err != nil {
		t.Fatal(err)
	}
	if got := fmt.Sprint(remaining(t, ch, org)); got != "[app-new logs-new metrics-new]" {
		t.Fatalf("after history 30 days: %s", got)
	}
}

// The tables of a database from before retention classes, as the earlier data
// API created them.
const (
	oldEventsDDL = `CREATE TABLE %s.events (
	organization_id String, event_id String, stream LowCardinality(String), kind LowCardinality(String),
	type LowCardinality(String), application_id String, application LowCardinality(String), device_id String,
	environment LowCardinality(String), ts DateTime64(6, 'UTC'), received_at DateTime64(6, 'UTC'),
	seq Nullable(Int64), schema_version UInt16, data String CODEC(ZSTD(3)),
	PROJECTION by_id (SELECT organization_id, event_id ORDER BY organization_id, event_id)
) ENGINE = MergeTree PARTITION BY toYYYYMM(ts) ORDER BY (organization_id, stream, ts, event_id)
TTL toDateTime(ts) + toIntervalDay(3650)`
	oldMetricsDDL = `CREATE TABLE %s.device_metrics (
	organization_id String, device_id String, name LowCardinality(String), ts DateTime64(6, 'UTC'),
	event_id String, value Float64 CODEC(Gorilla, ZSTD(1))
) ENGINE = ReplacingMergeTree PARTITION BY toYYYYMM(ts) ORDER BY (organization_id, device_id, name, ts, event_id)`
	oldViewSelect = `SELECT organization_id, device_id, k AS name, ts, event_id, JSONExtractFloat(data, k) AS value
	FROM %[1]s.events ARRAY JOIN JSONExtractKeys(data) AS k WHERE stream = 'meteor.device.metrics' AND device_id != ''`
)

func TestClickHouseMigratesOldTables(t *testing.T) {
	ctx := context.Background()
	db := "dataplane_migrate_test"
	opts := clickhouseTestOptions(t, db)
	dropClickHouseDB(t, opts)
	old, err := newClickHouse(opts)
	if err != nil {
		t.Fatal(err)
	}
	defer old.Close()
	for _, sql := range []string{
		"CREATE DATABASE " + db,
		fmt.Sprintf(oldEventsDDL, db),
		fmt.Sprintf(oldMetricsDDL, db),
		"CREATE TABLE " + db + ".device_metrics_backfill (done_at DateTime64(6, 'UTC')) ENGINE = MergeTree ORDER BY tuple()",
		"CREATE MATERIALIZED VIEW " + db + ".device_metrics_mv TO " + db + ".device_metrics AS " + fmt.Sprintf(oldViewSelect, db),
	} {
		if err := old.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	org := uuid.NewString()
	// Whole hour, so the reading below at +1 minute falls in the same hourly bucket.
	recent := time.Now().UTC().Add(-time.Hour).Truncate(time.Hour)
	batch := append(retentionEvents(org), metricEvent(org, "dev-1", "recent", recent, `{"cpu_percent":40,"agent_errors":0}`))
	if _, err := old.InsertEvents(ctx, batch); err != nil {
		t.Fatal(err)
	}
	ch, err := OpenClickHouse(ctx, opts)
	if err != nil {
		t.Fatal(err)
	}
	defer ch.Close()
	if got, want := remaining(t, ch, org), len(batch); len(got) != want {
		t.Fatalf("migration kept %d events, want %d: %v", len(got), want, got)
	}
	cols, err := ch.columns(ctx, "device_metrics")
	if err != nil || cols["event_id"] || !cols["value"] {
		t.Fatalf("device_metrics columns: %v %v", cols, err)
	}
	// 5 copied (3 cpu, recent cpu and agent_errors) + a snapshot row for each of the 4 snapshots.
	if n := countRows(t, ch, "SELECT count() AS n FROM "+db+".device_metrics FINAL"); n != 9 {
		t.Fatalf("device_metrics rows after migration: %d", n)
	}
	for _, table := range []string{"events_before_v1", "device_metrics_before_v1", "events_v1", "device_metrics_v1", "device_metrics_backfill", "schema_lock"} {
		if exists, err := ch.tableExists(ctx, table); err != nil || exists {
			t.Fatalf("%s left behind: %v", table, err)
		}
	}
	var ddl string
	ch.query(ctx, "SELECT create_table_query AS q FROM system.tables WHERE database = {db:String} AND name = 'events'",
		map[string]string{"db": db}, func(line []byte) error {
			var r struct {
				Q string `json:"q"`
			}
			json.Unmarshal(line, &r)
			ddl = r.Q
			return nil
		})
	if strings.Contains(ddl, " TTL ") || !strings.Contains(ddl, "retention_class") {
		t.Fatalf("events table: %s", ddl)
	}
	// The view works on the new tables, and Devices online reads device_metrics.
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{metricEvent(org, "dev-2", "after", recent.Add(time.Minute), `{"cpu_percent":50}`)}); err != nil {
		t.Fatal(err)
	}
	counts, err := ch.CountDevices(ctx, Query{OrganizationID: org, Stream: DeviceMetricsStream, Start: recent, End: recent.Add(time.Hour)}, time.Hour)
	if err != nil || len(counts) != 1 || counts[0].Devices != 2 {
		t.Fatalf("online devices after migration: %+v %v", counts, err)
	}
	// Opening again (another service, a restart) changes nothing.
	again, err := OpenClickHouse(ctx, opts)
	if err != nil {
		t.Fatal(err)
	}
	again.Close()
	if got := remaining(t, ch, org); len(got) != len(batch)+1 {
		t.Fatalf("second open changed data: %v", got)
	}
}

// A crash right after the swap leaves the old table under the staging name; the
// next start finishes the catch-up from it.
func TestClickHouseMigrationResumesAfterSwap(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_resume_test", true)
	ctx := context.Background()
	db := ch.database
	org := uuid.NewString()
	recent := time.Now().UTC().Add(-time.Hour).Truncate(time.Minute)
	// An event that only the old table has, as if it arrived during the copy.
	for _, sql := range []string{
		fmt.Sprintf(strings.Replace(oldEventsDDL, "%s.events", "%s.events_v1", 1), db),
		"ALTER TABLE " + db + ".schema_migrations DELETE WHERE 1 SETTINGS mutations_sync = 1",
	} {
		if err := ch.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	late := metricEvent(org, "dev-1", "late", recent, `{"cpu_percent":7}`)
	if err := ch.exec(ctx, "INSERT INTO "+db+".events_v1 ("+eventColumns+") VALUES ({org:String}, 'late', 'meteor.device.metrics', 'telemetry', 'device.metrics', '', '', 'dev-1', '', {ts:DateTime64(6, 'UTC')}, {ts:DateTime64(6, 'UTC')}, NULL, 1, '{\"cpu_percent\":7}')",
		map[string]string{"org": org, "ts": chTime(late.Time)}, nil); err != nil {
		t.Fatal(err)
	}
	again, err := OpenClickHouse(ctx, clickhouseTestOptions(t, db))
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	if got := remaining(t, again, org); fmt.Sprint(got) != "[late]" {
		t.Fatalf("caught up: %v", got)
	}
	if n := countRows(t, again, "SELECT count() AS n FROM "+db+".device_metrics FINAL WHERE organization_id = '"+org+"'"); n != 2 { // cpu_percent + snapshot row
		t.Fatalf("metrics of the caught-up event: %d", n)
	}
	if exists, _ := again.tableExists(ctx, "events_v1"); exists {
		t.Fatal("events_v1 left behind")
	}
}

// A second data API replica waits while the first one migrates.
func TestClickHouseSchemaLock(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_lock_test", true)
	ctx := context.Background()
	if err := ch.exec(ctx, "ALTER TABLE "+ch.database+".schema_migrations DELETE WHERE 1 SETTINGS mutations_sync = 1", nil, nil); err != nil {
		t.Fatal(err)
	}
	if got, err := ch.lockSchema(ctx); err != nil || !got {
		t.Fatalf("first lock: %v %v", got, err)
	}
	wctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	if err := ch.ensureSchema(wctx); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("second replica must wait for the lock: %v", err)
	}
	if err := ch.exec(ctx, "DROP TABLE "+ch.database+".schema_lock", nil, nil); err != nil {
		t.Fatal(err)
	}
	if err := ch.ensureSchema(ctx); err != nil {
		t.Fatal(err)
	}
	if v, err := ch.schemaVersion(ctx); err != nil || v != clickhouseSchemaVersion {
		t.Fatalf("version %d %v", v, err)
	}
}

// Without event_id, a redelivered snapshot has the same key and counts once.
func TestClickHouseDeviceMetricsFoldDuplicates(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_test", false)
	ctx := context.Background()
	org, dev := uuid.NewString(), uuid.NewString()
	base := time.Now().UTC().Add(-2 * time.Hour).Truncate(time.Hour)
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{
		metricEvent(org, dev, "a", base, `{"cpu_percent":12}`),
		metricEvent(org, dev, "b", base.Add(time.Minute), `{"cpu_percent":14}`),
	}); err != nil {
		t.Fatal(err)
	}
	// The same rows again, as a copy or catch-up would write them.
	if err := ch.exec(ctx, "INSERT INTO "+ch.database+".device_metrics "+ch.deviceMetricsSelect("AND organization_id = {org:String}"),
		map[string]string{"org": org}, nil); err != nil {
		t.Fatal(err)
	}
	got, err := ch.DeviceMetrics(ctx, DeviceMetricsQuery{OrganizationID: org, DeviceID: dev, Names: []string{"cpu_percent"},
		Start: base, End: base.Add(time.Hour), Bucket: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 1 || len(got[0].Points) != 1 || got[0].Points[0].Avg != 13 || got[0].Points[0].Count != 2 {
		t.Fatalf("duplicates must not skew the bucket: %+v", got)
	}
}
