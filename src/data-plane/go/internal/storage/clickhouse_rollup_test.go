package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"reflect"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func TestHourlyRange(t *testing.T) {
	h := func(hour, min int) time.Time { return time.Date(2026, 12, 14, hour, min, 0, 0, time.UTC) }
	for name, c := range map[string]struct {
		start, end, rolled time.Time
		bucket             time.Duration
		from, to           time.Time
		ok                 bool
	}{
		"partial hours at both ends": {h(1, 17), h(9, 40), h(12, 0), time.Hour, h(2, 0), h(9, 0), true},
		"aligned window":             {h(1, 0), h(9, 0), h(12, 0), 6 * time.Hour, h(1, 0), h(9, 0), true},
		"stops at the watermark":     {h(1, 0), h(9, 0), h(5, 0), time.Hour, h(1, 0), h(5, 0), true},
		"watermark before the start": {h(6, 0), h(9, 0), h(5, 0), time.Hour, time.Time{}, time.Time{}, false},
		"bucket not whole hours":     {h(1, 0), h(9, 0), h(12, 0), 15 * time.Minute, time.Time{}, time.Time{}, false},
		"nothing rolled up":          {h(1, 0), h(9, 0), time.Time{}, time.Hour, time.Time{}, time.Time{}, false},
		"open window":                {time.Time{}, h(9, 0), h(12, 0), time.Hour, time.Time{}, time.Time{}, false},
		"less than a whole hour":     {h(1, 10), h(1, 50), h(12, 0), time.Hour, time.Time{}, time.Time{}, false},
	} {
		from, to, ok := hourlyRange(c.start, c.end, c.bucket, c.rolled)
		if ok != c.ok || (ok && (!from.Equal(c.from) || !to.Equal(c.to))) {
			t.Errorf("%s: got %v %v %v", name, from, to, ok)
		}
	}
}

type hourRow struct {
	Name    string  `json:"name"`
	Hour    int64   `json:"h"`
	Min     float64 `json:"min_value"`
	Max     float64 `json:"max_value"`
	Sum     float64 `json:"sum_value"`
	Samples int64   `json:"samples"`
}

// hourlyRows returns the summaries of one device, by "name@HH:MM" (UTC hour of day).
func hourlyRows(t *testing.T, ch *ClickHouse, org string) map[string]hourRow {
	t.Helper()
	out := map[string]hourRow{}
	err := ch.query(context.Background(), `SELECT name, toInt64(toUnixTimestamp(hour)) AS h, min_value, max_value, sum_value, toInt64(samples) AS samples
		FROM `+ch.database+`.device_metrics_1h FINAL WHERE organization_id = {org:String}`, map[string]string{"org": org},
		func(line []byte) error {
			var r hourRow
			if err := json.Unmarshal(line, &r); err != nil {
				return err
			}
			key := r.Name + "@" + time.Unix(r.Hour, 0).UTC().Format("01-02T15")
			if _, dup := out[key]; dup {
				return fmt.Errorf("%s twice after FINAL", key)
			}
			out[key] = r
			return nil
		})
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func TestClickHouseRollup(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_rollup_test", true)
	ctx := context.Background()
	org, dev := uuid.NewString(), uuid.NewString()
	at := func(day, hour, min int) time.Time { return time.Date(2026, 12, day, hour, min, 0, 0, time.UTC) }
	insert := func(id string, ts time.Time, cpu int) {
		t.Helper()
		if _, err := ch.InsertEvents(ctx, []*envelope.Event{metricEvent(org, dev, id, ts, fmt.Sprintf(`{"cpu_percent":%d}`, cpu))}); err != nil {
			t.Fatal(err)
		}
	}
	insert("a", at(18, 9, 0), 10)
	insert("b", at(18, 9, 1), 20)
	insert("c", at(18, 9, 2), 30)
	insert("d", at(18, 11, 5), 40)
	insert("e", at(18, 12, 5), 50) // the current hour: not finished
	// The same rows again, as a redelivery that has not merged yet.
	if err := ch.exec(ctx, "INSERT INTO "+ch.database+".device_metrics "+ch.deviceMetricsSelect("AND organization_id = {org:String}"),
		map[string]string{"org": org}, nil); err != nil {
		t.Fatal(err)
	}

	now := at(18, 12, 30)
	rolled, err := ch.rollup(ctx, now)
	if err != nil || !rolled.Equal(at(18, 12, 0)) {
		t.Fatalf("first run: %v %v", rolled, err)
	}
	rows := hourlyRows(t, ch, org)
	if got := rows["cpu_percent@12-18T09"]; got != (hourRow{"cpu_percent", got.Hour, 10, 30, 60, 3}) {
		t.Fatalf("09:00 counted duplicates or lost samples: %+v", got)
	}
	if rows["_snapshot@12-18T09"].Samples != 3 || rows["cpu_percent@12-18T11"].Sum != 40 {
		t.Fatalf("rows: %+v", rows)
	}
	if _, ok := rows["cpu_percent@12-18T12"]; ok {
		t.Fatal("an unfinished hour was rolled up")
	}

	// Late snapshots: one within the last 6 hours is counted on the next run, an
	// older one stays raw only.
	insert("late", at(18, 9, 30), 70)
	insert("too-late", at(18, 3, 0), 99)
	if rolled, err = ch.rollup(ctx, now.Add(time.Hour)); err != nil || !rolled.Equal(at(18, 13, 0)) {
		t.Fatalf("second run: %v %v", rolled, err)
	}
	rows = hourlyRows(t, ch, org)
	if got := rows["cpu_percent@12-18T09"]; got.Samples != 4 || got.Max != 70 {
		t.Fatalf("late snapshot not counted: %+v", got)
	}
	if _, ok := rows["cpu_percent@12-18T03"]; ok {
		t.Fatal("a snapshot later than 6 hours was rolled up")
	}
	if rows["cpu_percent@12-18T12"].Sum != 50 {
		t.Fatalf("12:00 after it finished: %+v", rows)
	}

	// A restart carries on from the watermark and catches up the days missed.
	insert("while-down", at(20, 5, 0), 60)
	again, err := OpenClickHouse(ctx, clickhouseTestOptions(t, ch.database))
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	if w, err := again.rolledUntil(ctx); err != nil || !w.Equal(at(18, 13, 0)) {
		t.Fatalf("watermark after restart: %v %v", w, err)
	}
	if rolled, err = again.rollup(ctx, at(21, 12, 30)); err != nil || !rolled.Equal(at(21, 12, 0)) {
		t.Fatalf("catch-up: %v %v", rolled, err)
	}
	if got := hourlyRows(t, again, org)["cpu_percent@12-20T05"]; got.Sum != 60 {
		t.Fatalf("hour missed while down: %+v", got)
	}
}

// A database at version 1 (retention classes, no summaries) gets the new tables
// on the next start; the next run fills them from the raw rows kept.
func TestClickHouseUpgradesV1ToHourly(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_rollup_v1_test", true)
	ctx := context.Background()
	db := ch.database
	for _, sql := range []string{
		"DROP TABLE " + db + ".device_metrics_1h",
		"DROP TABLE " + db + ".retention_progress",
		"ALTER TABLE " + db + ".schema_migrations DELETE WHERE version >= 2 SETTINGS mutations_sync = 1",
	} {
		if err := ch.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	org := uuid.NewString()
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{metricEvent(org, "dev-1", "a", retentionNow.Add(-48*time.Hour), `{"cpu_percent":3}`)}); err != nil {
		t.Fatal(err)
	}
	again, err := OpenClickHouse(ctx, clickhouseTestOptions(t, db))
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	if v, err := again.schemaVersion(ctx); err != nil || v != clickhouseSchemaVersion {
		t.Fatalf("version %d %v", v, err)
	}
	if _, err := again.Expire(ctx, DefaultRetention(), retentionNow); err != nil {
		t.Fatal(err)
	}
	if got := hourlyRows(t, again, org)["cpu_percent@12-16T12"]; got.Sum != 3 {
		t.Fatalf("raw rows kept before the upgrade are not summarized: %+v", got)
	}
}

func TestClickHouseKeepsRawMetricsUntilRolledUp(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_rollup_drop_test", true)
	ctx := context.Background()
	org := uuid.NewString()
	old := time.Date(2026, 11, 4, 10, 0, 0, 0, time.UTC) // 44 days before retentionNow; week of Nov 2
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{metricEvent(org, "dev-1", "old", old, `{"cpu_percent":5}`)}); err != nil {
		t.Fatal(err)
	}
	// An hourly summary past its 730 days.
	if err := ch.exec(ctx, "INSERT INTO "+ch.database+".device_metrics_1h (organization_id, device_id, name, hour, min_value, max_value, sum_value, samples, rolled_at) "+
		"VALUES ({org:String}, 'dev-1', 'cpu_percent', '2024-11-05 10:00:00', 1, 1, 1, 1, now64(6))", map[string]string{"org": org}, nil); err != nil {
		t.Fatal(err)
	}
	raw := "SELECT count() AS n FROM " + ch.database + ".device_metrics"
	for i, rolled := range []time.Time{{}, time.Date(2026, 11, 8, 0, 0, 0, 0, time.UTC)} {
		res, err := ch.dropExpired(ctx, DefaultRetention(), retentionNow, rolled, nil)
		if err != nil {
			t.Fatal(err)
		}
		if n := countRows(t, ch, raw); n != 2 {
			t.Fatalf("raw metrics dropped before rolled up (watermark %v): %d rows left", rolled, n)
		}
		want := "[]"
		if i == 0 {
			// The summary past 730 days, and the snapshot JSON past its 7.
			want = "[{metrics_1h device_metrics_1h 1 1} {metric_snapshots events 1 1}]"
		}
		if got := fmt.Sprint(res.Removed); got != want {
			t.Fatalf("removed %s, want %s", got, want)
		}
	}
	res, err := ch.Expire(ctx, DefaultRetention(), retentionNow)
	if err != nil {
		t.Fatal(err)
	}
	if n := countRows(t, ch, raw); n != 0 {
		t.Fatalf("raw metrics past their period after the rollup: %d", n)
	}
	if got := hourlyRows(t, ch, org)["cpu_percent@11-04T10"]; got.Sum != 5 {
		t.Fatalf("the dropped week is not in the summaries: %+v", got)
	}
	if !res.RolledUntil.Equal(time.Date(2026, 12, 18, 11, 0, 0, 0, time.UTC)) {
		t.Fatalf("watermark: %v", res.RolledUntil)
	}
	if got := fmt.Sprint(res.Removed); got != "[{metrics device_metrics 1 2}]" {
		t.Fatalf("removed: %s", got)
	}
	if o := res.Oldest[ClassMetrics1h]; !o.Equal(time.Date(2026, 11, 1, 0, 0, 0, 0, time.UTC)) {
		t.Fatalf("oldest hourly month: %v", o)
	}
}

// Charts and Devices online give the same answer from the hourly summaries as
// from the raw rows, and keep doing so once the raw rows are gone.
func TestClickHouseHourlyReadsMatchRaw(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_rollup_read_test", true)
	ctx := context.Background()
	org := uuid.NewString()
	devs := []string{uuid.NewString(), uuid.NewString()}
	base := time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	var batch []*envelope.Event
	for i := 0; i < 30*6; i++ { // every 10 minutes for 30 hours
		for d, dev := range devs {
			if d == 1 && i%18 >= 6 {
				continue // the second device reports one hour in three
			}
			data := fmt.Sprintf(`{"cpu_percent":%d,"memory_percent":%d}`, (i*7+d)%50, 40+i%9)
			batch = append(batch, metricEvent(org, dev, fmt.Sprintf("%d-%d", i, d), base.Add(time.Duration(i)*10*time.Minute), data))
		}
	}
	if _, err := ch.InsertEvents(ctx, batch); err != nil {
		t.Fatal(err)
	}
	if err := ch.exec(ctx, "INSERT INTO "+ch.database+".device_metrics "+ch.deviceMetricsSelect("AND organization_id = {org:String}"),
		map[string]string{"org": org}, nil); err != nil {
		t.Fatal(err)
	}
	rolled, err := ch.rollup(ctx, base.Add(24*time.Hour+30*time.Minute))
	if err != nil || !rolled.Equal(base.Add(24*time.Hour)) {
		t.Fatalf("rollup: %v %v", rolled, err)
	}

	start, end := base.Add(17*time.Minute), base.Add(30*time.Hour)
	type answer struct {
		series []MetricSeries
		online []DeviceCount
	}
	read := func(bucket time.Duration, rolled time.Time) answer {
		t.Helper()
		s, err := ch.deviceMetrics(ctx, DeviceMetricsQuery{OrganizationID: org, DeviceID: devs[0],
			Names: []string{"cpu_percent", "memory_percent"}, Start: start, End: end, Bucket: bucket}, rolled)
		if err != nil {
			t.Fatal(err)
		}
		n, err := ch.countDevices(ctx, Query{OrganizationID: org, Stream: DeviceMetricsStream, Start: start, End: end}, bucket, rolled)
		if err != nil {
			t.Fatal(err)
		}
		return answer{s, n}
	}
	buckets := []time.Duration{time.Hour, 6 * time.Hour}
	fromRaw := map[time.Duration]answer{}
	for _, b := range buckets {
		fromRaw[b] = read(b, time.Time{})
		if got := read(b, rolled); !reflect.DeepEqual(got, fromRaw[b]) {
			t.Fatalf("bucket %v: hourly %+v\nraw %+v", b, got, fromRaw[b])
		}
	}
	hourly := fromRaw[time.Hour]
	if last := hourly.series[0].Points[len(hourly.series[0].Points)-1]; !last.Start.Equal(base.Add(29 * time.Hour)) {
		t.Fatalf("newest hour missing: %+v", last)
	}
	if first := hourly.online[0]; !first.Start.Equal(base) || first.Devices != 2 {
		t.Fatalf("first bucket: %+v", first)
	}

	// Without the raw rows of the hours rolled up, the public reads still agree.
	if err := ch.exec(ctx, "ALTER TABLE "+ch.database+".device_metrics DELETE WHERE ts >= {from:DateTime64(6, 'UTC')} AND ts < {to:DateTime64(6, 'UTC')} SETTINGS mutations_sync = 1",
		map[string]string{"from": chTime(base.Add(time.Hour)), "to": chTime(rolled)}, nil); err != nil {
		t.Fatal(err)
	}
	for _, b := range buckets {
		s, err := ch.DeviceMetrics(ctx, DeviceMetricsQuery{OrganizationID: org, DeviceID: devs[0],
			Names: []string{"cpu_percent", "memory_percent"}, Start: start, End: end, Bucket: b})
		if err != nil {
			t.Fatal(err)
		}
		n, err := ch.CountDevices(ctx, Query{OrganizationID: org, Stream: DeviceMetricsStream, Start: start, End: end}, b)
		if err != nil {
			t.Fatal(err)
		}
		if got := (answer{s, n}); !reflect.DeepEqual(got, fromRaw[b]) {
			t.Fatalf("bucket %v from summaries: %+v\nwant %+v", b, got, fromRaw[b])
		}
	}
}
