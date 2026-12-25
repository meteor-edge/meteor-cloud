package storage

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func appEvent(org, dev, appID, app, id, stream string, ts time.Time, data string) *envelope.Event {
	return &envelope.Event{ID: id, SchemaVersion: 1, Kind: envelope.KindTelemetry, Type: stream, Stream: stream,
		OrganizationID: org, ApplicationID: appID, Application: app, DeviceID: dev, Time: ts, ReceivedAt: ts,
		Data: json.RawMessage(data)}
}

func TestAppMetricsUnsupportedOnMemory(t *testing.T) {
	ctx := context.Background()
	m := NewMemory()
	if _, err := QueryAppStreams(ctx, m, AppStreamsQuery{}); !errors.Is(err, ErrAppMetricsUnsupported) {
		t.Fatalf("streams: %v", err)
	}
	if _, err := QueryAppMetrics(ctx, m, AppMetricsQuery{Bucket: time.Minute}); !errors.Is(err, ErrAppMetricsUnsupported) {
		t.Fatalf("metrics: %v", err)
	}
	split := &Split{Store: NewMemory(), Events: NewMemory()}
	if _, err := QueryAppMetrics(ctx, split, AppMetricsQuery{Bucket: time.Minute}); !errors.Is(err, ErrAppMetricsUnsupported) {
		t.Fatalf("split: %v", err)
	}
	if _, err := QueryAppMetrics(ctx, m, AppMetricsQuery{Bucket: time.Millisecond}); err == nil {
		t.Fatal("a sub-second bucket must be refused")
	}
}

// appMetricsStores are the stores that chart app data: ClickHouse when
// DATAPLANE_TEST_CLICKHOUSE_URL is set, PostgreSQL when DATAPLANE_TEST_DATABASE_URL is.
func appMetricsStores(t *testing.T, chDB string) map[string]EventStore {
	t.Helper()
	out := map[string]EventStore{}
	if os.Getenv("DATAPLANE_TEST_CLICKHOUSE_URL") != "" {
		out["clickhouse"] = openTestClickHouse(t, chDB)
	}
	if url := os.Getenv("DATAPLANE_TEST_DATABASE_URL"); url != "" {
		pg, err := OpenPostgres(context.Background(), url, 4, 5*time.Second)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(pg.Close)
		out["postgres"] = pg
	}
	if len(out) == 0 {
		t.Skip("neither DATAPLANE_TEST_CLICKHOUSE_URL nor DATAPLANE_TEST_DATABASE_URL is set")
	}
	return out
}

func openTestClickHouse(t *testing.T, db string) *ClickHouse {
	t.Helper()
	url := os.Getenv("DATAPLANE_TEST_CLICKHOUSE_URL")
	if url == "" {
		t.Skip("DATAPLANE_TEST_CLICKHOUSE_URL is not set")
	}
	ch, err := OpenClickHouse(context.Background(), ClickHouseOptions{URL: url, Database: db,
		Password: os.Getenv("DATAPLANE_TEST_CLICKHOUSE_PASSWORD"), QueryTimeout: 5 * time.Second})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(ch.Close)
	return ch
}

func TestAppMetrics(t *testing.T) {
	for name, ch := range appMetricsStores(t, "dataplane_app_metrics_test") {
		t.Run(name, func(t *testing.T) {
			ctx := context.Background()
			org, other := uuid.NewString(), uuid.NewString()
			dev, dev2 := uuid.NewString(), uuid.NewString()
			appA, appB := uuid.NewString(), uuid.NewString()
			base := time.Now().UTC().Add(-time.Hour).Truncate(time.Minute)
			many := map[string]int{}
			for i := 0; i < AppMetricsMaxFields+10; i++ {
				many[fmt.Sprintf("k%03d", i)] = i
			}
			manyJSON, _ := json.Marshal(many)
			batch := []*envelope.Event{
				appEvent(org, dev, appA, "energy", "a1", "energy.metrics", base,
					`{"soc_percent":80,"charging":true,"mode":"eco","phases":{"l1":230,"l2":"x","deep":{"v":1}},"list":[1,2],"bad key":1}`),
				appEvent(org, dev, appA, "energy", "a2", "energy.metrics", base.Add(30*time.Second), `{"soc_percent":90,"charging":false}`),
				// The same stream name from another application stays separate.
				appEvent(org, dev, appB, "solar", "b1", "energy.metrics", base, `{"soc_percent":10}`),
				// Another device or organization must not leak in.
				appEvent(org, dev2, appA, "energy", "c1", "energy.metrics", base, `{"soc_percent":1}`),
				appEvent(other, dev, appA, "energy", "d1", "energy.metrics", base, `{"soc_percent":1}`),
				// Platform streams and events without a device are not app metrics.
				appEvent(org, dev, appA, "energy", "p1", DeviceMetricsStream, base, `{"cpu_percent":50}`),
				appEvent(org, "", appA, "energy", "n1", "energy.metrics", base, `{"soc_percent":5}`),
				// Too many fields: the first AppMetricsMaxFields are kept.
				appEvent(org, dev, appA, "energy", "w1", "wide.stream", base, string(manyJSON)),
				appEvent(org, dev, appA, "energy", "l1", "long.stream", base, `{"`+strings.Repeat("x", AppMetricsMaxFieldLen+1)+`":1,"ok":2}`),
			}
			if _, err := ch.InsertEvents(ctx, batch); err != nil {
				t.Fatal(err)
			}
			q := AppMetricsQuery{OrganizationID: org, DeviceID: dev, ApplicationID: appA, Stream: "energy.metrics",
				Fields: []string{"soc_percent", "charging", "phases.l1", "phases.l2", "mode", "phases.deep.v"},
				Start:  base, End: base.Add(time.Hour), Bucket: time.Hour}
			got, err := QueryAppMetrics(ctx, ch, q)
			if err != nil {
				t.Fatal(err)
			}
			if len(got) != 6 {
				t.Fatalf("one series per field: %+v", got)
			}
			want := map[string]float64{"soc_percent": 85, "charging": 0.5, "phases.l1": 230}
			for _, s := range got {
				w, ok := want[s.Name]
				if !ok {
					if len(s.Points) != 0 {
						t.Fatalf("%s is not numeric or too deep: %+v", s.Name, s.Points)
					}
					continue
				}
				if len(s.Points) != 1 || s.Points[0].Avg != w {
					t.Fatalf("%s: %+v", s.Name, s.Points)
				}
			}
			q.ApplicationID = appB
			q.Fields = []string{"soc_percent"}
			if got, _ := QueryAppMetrics(ctx, ch, q); len(got[0].Points) != 1 || got[0].Points[0].Avg != 10 {
				t.Fatalf("other application: %+v", got)
			}

			res, err := QueryAppStreams(ctx, ch, AppStreamsQuery{OrganizationID: org, DeviceID: dev, Since: base.Add(-time.Minute)})
			if err != nil {
				t.Fatal(err)
			}
			byKey := map[string]AppStream{}
			for _, s := range res.Streams {
				byKey[s.Application+"/"+s.Stream] = s
			}
			if len(byKey) != 4 || res.MoreStreams != 0 || energy0(res).MoreFields != 0 {
				t.Fatalf("streams: %+v", res.Streams)
			}
			energy := byKey["energy/energy.metrics"]
			// Most recently seen first: phases.l1 only came in the older event.
			if strings.Join(energy.Fields, ",") != "charging,soc_percent,phases.l1" || energy.ApplicationID != appA {
				t.Fatalf("energy fields: %+v", energy)
			}
			if f := byKey["solar/energy.metrics"].Fields; len(f) != 1 || f[0] != "soc_percent" {
				t.Fatalf("solar: %+v", f)
			}
			if w := byKey["energy/wide.stream"]; len(w.Fields)+w.MoreFields != AppMetricsMaxFields {
				t.Fatalf("wide stream keeps %d fields: %d+%d", AppMetricsMaxFields, len(w.Fields), w.MoreFields)
			}
			if l := byKey["energy/long.stream"].Fields; len(l) != 1 || l[0] != "ok" {
				t.Fatalf("too long a field is dropped, not the event: %+v", l)
			}
			// Discovery is bounded in time.
			if res, _ := QueryAppStreams(ctx, ch, AppStreamsQuery{OrganizationID: org, DeviceID: dev, Since: base.Add(time.Minute)}); len(res.Streams) != 0 {
				t.Fatalf("since: %+v", res.Streams)
			}
		})
	}
}

func energy0(res AppStreamsResult) AppStream {
	for _, s := range res.Streams {
		if s.Stream == "energy.metrics" {
			return s
		}
	}
	return AppStream{}
}

// Discovery keeps the most recent streams and fields and counts exactly what it left out.
func TestAppStreamsCaps(t *testing.T) {
	for name, ch := range appMetricsStores(t, "dataplane_app_metrics_test") {
		t.Run(name, func(t *testing.T) {
			ctx := context.Background()
			org, dev, app := uuid.NewString(), uuid.NewString(), uuid.NewString()
			base := time.Now().UTC().Add(-time.Hour).Truncate(time.Minute)
			var batch []*envelope.Event
			for i := 0; i < AppStreamsMax+3; i++ {
				batch = append(batch, appEvent(org, dev, app, "a", fmt.Sprintf("s%d", i), fmt.Sprintf("s%02d.x", i),
					base.Add(time.Duration(i)*time.Second), `{"v":1}`))
			}
			wide := map[string]int{}
			for i := 0; i < AppStreamFieldsMax+5; i++ {
				wide[fmt.Sprintf("f%02d", i)] = i
			}
			raw, _ := json.Marshal(wide)
			// The widest stream is also the most recent.
			batch = append(batch, appEvent(org, dev, app, "a", "w", "wide.x", base.Add(time.Minute), string(raw)))
			if _, err := ch.InsertEvents(ctx, batch); err != nil {
				t.Fatal(err)
			}
			res, err := QueryAppStreams(ctx, ch, AppStreamsQuery{OrganizationID: org, DeviceID: dev, Since: base.Add(-time.Minute)})
			if err != nil {
				t.Fatal(err)
			}
			if len(res.Streams) != AppStreamsMax || res.MoreStreams != 4 {
				t.Fatalf("streams: %d more %d", len(res.Streams), res.MoreStreams)
			}
			w := res.Streams[0]
			if w.Stream != "wide.x" || len(w.Fields) != AppStreamFieldsMax || w.MoreFields != 5 || w.Fields[0] != "f00" {
				t.Fatalf("wide: %+v", w)
			}
			// The oldest streams are the ones left out.
			if last := res.Streams[len(res.Streams)-1]; last.Stream != "s04.x" {
				t.Fatalf("oldest kept: %s", last.Stream)
			}
		})
	}
}

// Upgrading a database at version 2 creates app_metrics at once; the retention
// job copies the app events stored before. Copies of an event fold into one,
// separate events at the same time both count.
func TestClickHouseAppMetricsUpgradeFromV2(t *testing.T) {
	db := "dataplane_app_backfill_test"
	ch := openTestClickHouse(t, db)
	ctx := context.Background()
	for _, sql := range []string{
		"DROP VIEW IF EXISTS " + db + ".app_metrics_mv",
		"DROP TABLE IF EXISTS " + db + ".app_metrics",
		"ALTER TABLE " + db + ".schema_migrations DELETE WHERE version >= 3 SETTINGS mutations_sync = 1",
		"ALTER TABLE " + db + ".retention_progress DELETE WHERE job LIKE 'app_metrics%' SETTINGS mutations_sync = 1",
	} {
		if err := ch.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	// The table as the build before version 3 made it.
	if err := ch.exec(ctx, `CREATE TABLE `+db+`.app_metrics (organization_id String, device_id String, application_id String,
		application String, stream String, field String, ts DateTime64(6, 'UTC'), event_id String, value Float64)
		ENGINE = ReplacingMergeTree ORDER BY (organization_id, device_id, application_id, stream, field, ts, event_id)`, nil, nil); err != nil {
		t.Fatal(err)
	}
	org, dev, app := uuid.NewString(), uuid.NewString(), uuid.NewString()
	base := time.Now().UTC().Add(-2 * time.Hour).Truncate(time.Hour)
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{appEvent(org, dev, app, "energy", "old", "energy.metrics", base, `{"soc":10}`)}); err != nil {
		t.Fatal(err)
	}
	again := openTestClickHouse(t, db)
	if v, err := again.schemaVersion(ctx); err != nil || v != clickhouseSchemaVersion {
		t.Fatalf("version %d %v", v, err)
	}
	if _, err := again.InsertEvents(ctx, []*envelope.Event{
		appEvent(org, dev, app, "energy", "new", "energy.metrics", base.Add(time.Minute), `{"soc":20}`),
		appEvent(org, dev, app, "energy", "same-time", "energy.metrics", base.Add(time.Minute), `{"soc":30}`),
	}); err != nil {
		t.Fatal(err)
	}
	q := AppMetricsQuery{OrganizationID: org, DeviceID: dev, ApplicationID: app, Stream: "energy.metrics", Fields: []string{"soc"},
		Start: base, End: base.Add(time.Hour), Bucket: time.Hour}
	got, err := again.AppMetrics(ctx, q)
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 1 || got[0].Points[0].Avg != 25 || got[0].Points[0].Count != 2 {
		t.Fatalf("before the copy only the view's rows: %+v", got)
	}
	if _, err := again.Expire(ctx, DefaultRetention(), time.Now().UTC()); err != nil {
		t.Fatal(err)
	}
	if got, _ = again.AppMetrics(ctx, q); len(got) != 1 || got[0].Points[0].Avg != 20 || got[0].Points[0].Count != 3 {
		t.Fatalf("after the copy: %+v", got)
	}
	// Copying everything again (a crash between a day and its progress row) changes nothing.
	if err := again.exec(ctx, "INSERT INTO "+db+".app_metrics ("+appMetricsColumns+") "+again.appMetricsSelect(""), nil, nil); err != nil {
		t.Fatal(err)
	}
	if err := again.fillAppMetrics(ctx); err != nil {
		t.Fatal(err)
	}
	if got, _ = again.AppMetrics(ctx, q); got[0].Points[0].Avg != 20 || got[0].Points[0].Count != 3 {
		t.Fatalf("duplicates must not skew the bucket: %+v", got)
	}
}

// The history copy keeps events at its edges: one dated 1970 (no age limit) and
// one received before the cutoff whose device clock was far ahead.
func TestClickHouseAppMetricsFillEdges(t *testing.T) {
	db := "dataplane_app_fill_edges_test"
	ch := openTestClickHouse(t, db)
	ctx := context.Background()
	for _, sql := range []string{
		"DROP VIEW IF EXISTS " + db + ".app_metrics_mv",
		"TRUNCATE TABLE " + db + ".app_metrics",
		"ALTER TABLE " + db + ".retention_progress DELETE WHERE job LIKE 'app_metrics%' SETTINGS mutations_sync = 1",
	} {
		if err := ch.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	org, dev, app := uuid.NewString(), uuid.NewString(), uuid.NewString()
	now := time.Now().UTC().Truncate(time.Second)
	epoch := appEvent(org, dev, app, "energy", "epoch", "energy.metrics", time.Unix(0, 0).UTC(), `{"soc":1}`)
	ahead := appEvent(org, dev, app, "energy", "ahead", "energy.metrics", now.Add(30*time.Minute), `{"soc":2}`)
	ahead.ReceivedAt = now
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{epoch, ahead}); err != nil {
		t.Fatal(err)
	}
	if err := ch.migrateToV3(ctx); err != nil {
		t.Fatal(err)
	}
	if err := ch.fillAppMetrics(ctx); err != nil {
		t.Fatal(err)
	}
	for _, w := range []struct {
		at   time.Time
		want float64
	}{{time.Unix(0, 0).UTC(), 1}, {now.Add(30 * time.Minute), 2}} {
		got, err := ch.AppMetrics(ctx, AppMetricsQuery{OrganizationID: org, DeviceID: dev, ApplicationID: app, Stream: "energy.metrics",
			Fields: []string{"soc"}, Start: w.at, End: w.at.Add(time.Minute), Bucket: time.Minute})
		if err != nil || len(got) != 1 || got[0].Points[0].Avg != w.want {
			t.Fatalf("at %s: %+v %v", w.at, got, err)
		}
	}
}

// A data plane from before version 3 recreating its own table is noticed.
func TestClickHouseAppMetricsLayoutCheck(t *testing.T) {
	db := "dataplane_app_layout_test"
	ch := openTestClickHouse(t, db)
	ctx := context.Background()
	if ok, err := ch.appMetricsCurrent(ctx); err != nil || !ok {
		t.Fatalf("fresh: %v %v", ok, err)
	}
	if err := ch.exec(ctx, "DROP VIEW "+db+".app_metrics_mv", nil, nil); err != nil {
		t.Fatal(err)
	}
	if err := ch.exec(ctx, "CREATE MATERIALIZED VIEW "+db+".app_metrics_mv TO "+db+".app_metrics AS SELECT organization_id FROM "+db+".events", nil, nil); err != nil {
		t.Fatal(err)
	}
	if ok, _ := ch.appMetricsCurrent(ctx); ok {
		t.Fatal("an old view must not pass")
	}
	if err := ch.migrateToV3(ctx); err != nil {
		t.Fatal(err)
	}
	if ok, err := ch.appMetricsCurrent(ctx); err != nil || !ok {
		t.Fatalf("after repair: %v %v", ok, err)
	}
}

func TestAppMetricsCSV(t *testing.T) {
	for name, ch := range appMetricsStores(t, "dataplane_app_metrics_csv_test") {
		t.Run(name, func(t *testing.T) {
			ctx := context.Background()
			org, dev, app, other := uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString()
			base := time.Now().UTC().Add(-time.Hour).Truncate(time.Minute)
			batch := []*envelope.Event{
				appEvent(org, dev, app, "energy", "a1", "energy.metrics", base, `{"soc":80.5,"time":7,"phases":{"l1":230}}`),
				appEvent(org, dev, app, "energy", "a2", "energy.metrics", base.Add(time.Second), `{"soc":81}`),
				// Two events at the same time stay two rows.
				appEvent(org, dev, app, "energy", "a3", "energy.metrics", base.Add(time.Second), `{"phases":{"l1":231}}`),
				// Another application, a copy of a1, and an event outside the window must not show.
				appEvent(org, dev, other, "solar", "b1", "energy.metrics", base, `{"soc":1}`),
				appEvent(org, dev, app, "energy", "a1", "energy.metrics", base, `{"soc":80.5,"time":7,"phases":{"l1":230}}`),
				appEvent(org, dev, app, "energy", "a4", "energy.metrics", base.Add(2*time.Hour), `{"soc":99}`),
			}
			if _, err := ch.InsertEvents(ctx, batch); err != nil {
				t.Fatal(err)
			}
			q := AppMetricsQuery{OrganizationID: org, DeviceID: dev, ApplicationID: app, Stream: "energy.metrics",
				Fields: []string{"soc", "phases.l1", "time"}, Start: base, End: base.Add(time.Hour)}
			read := func(q AppMetricsQuery) string {
				t.Helper()
				var got string
				if err := AppMetricsCSV(ctx, ch, q, func(r io.Reader) error {
					b, err := io.ReadAll(r)
					got = string(b)
					return err
				}); err != nil {
					t.Fatal(err)
				}
				return got
			}
			got := read(q)
			ts := func(d time.Duration) string { return base.Add(d).Format("2006-01-02 15:04:05.000000") }
			lines := strings.Split(strings.TrimSpace(got), "\n")
			if len(lines) != 4 || lines[0] != `"time","soc","phases.l1","field_time"` || lines[1] != `"`+ts(0)+`",80.5,230,7` {
				t.Fatalf("csv:\n%s", got)
			}
			// The two events at the same second, in either order, each with only its own field.
			rest := []string{lines[2], lines[3]}
			slices.Sort(rest)
			if rest[0] != `"`+ts(time.Second)+`",,231,` || rest[1] != `"`+ts(time.Second)+`",81,,` {
				t.Fatalf("csv:\n%s", got)
			}
			// Fields named like app_metrics columns, and a field that is already "field_time".
			batch = []*envelope.Event{appEvent(org, dev, app, "energy", "v1", "names.metrics", base,
				`{"value":3,"ts":4,"field":5,"event_hash":6,"time":7,"field_time":8}`)}
			if _, err := ch.InsertEvents(ctx, batch); err != nil {
				t.Fatal(err)
			}
			q.Stream, q.Fields = "names.metrics", []string{"value", "ts", "field", "event_hash", "time", "field_time"}
			if got := read(q); got != `"time","value","ts","field","event_hash","field_field_time","field_time"`+"\n"+
				`"`+ts(0)+`",3,4,5,6,7,8`+"\n" {
				t.Fatalf("csv:\n%s", got)
			}
			if err := AppMetricsCSV(ctx, NewMemory(), q, func(io.Reader) error { return nil }); !errors.Is(err, ErrAppMetricsUnsupported) {
				t.Fatalf("memory store: %v", err)
			}
		})
	}
}

// PostgreSQL reads app fields from the events themselves: a number too large
// or too small for a float is skipped, not an error, and arrays are not looked into.
func TestPostgresAppMetricsOddValues(t *testing.T) {
	url := os.Getenv("DATAPLANE_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("DATAPLANE_TEST_DATABASE_URL is not set")
	}
	pg, err := OpenPostgres(context.Background(), url, 4, 5*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pg.Close)
	ctx := context.Background()
	org, dev, app := uuid.NewString(), uuid.NewString(), uuid.NewString()
	base := time.Now().UTC().Add(-time.Hour).Truncate(time.Minute)
	if _, err := pg.InsertEvents(ctx, []*envelope.Event{
		appEvent(org, dev, app, "energy", "a1", "energy.metrics", base, `{"v":1e400,"w":1e-400,"list":[5],"x":2}`),
		appEvent(org, dev, app, "energy", "a2", "energy.metrics", base.Add(time.Second), `[1,2]`),
	}); err != nil {
		t.Fatal(err)
	}
	got, err := QueryAppMetrics(ctx, pg, AppMetricsQuery{OrganizationID: org, DeviceID: dev, ApplicationID: app, Stream: "energy.metrics",
		Fields: []string{"v", "w", "list.0", "x"}, Start: base, End: base.Add(time.Hour), Bucket: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range got {
		if (s.Name == "x") != (len(s.Points) == 1) {
			t.Fatalf("%s: %+v", s.Name, s.Points)
		}
	}
	// Many newer messages without numbers do not hide the stream's fields, nor
	// move when it was last seen.
	var status []*envelope.Event
	for i := 0; i < pgAppStreamsSample+20; i++ {
		status = append(status, appEvent(org, dev, app, "energy", fmt.Sprintf("s%d", i), "energy.metrics",
			base.Add(time.Minute+time.Duration(i)*time.Second), `{"status":"ok"}`))
	}
	if _, err := pg.InsertEvents(ctx, status); err != nil {
		t.Fatal(err)
	}
	res, err := QueryAppStreams(ctx, pg, AppStreamsQuery{OrganizationID: org, DeviceID: dev, Since: base.Add(-time.Minute)})
	if err != nil || len(res.Streams) != 1 || strings.Join(res.Streams[0].Fields, ",") != "x" || !res.Streams[0].LastSeen.Equal(base) {
		t.Fatalf("streams: %+v %v", res.Streams, err)
	}
	if got := csvNumber(1e21) + " " + csvNumber(1e-7) + " " + csvNumber(1500000) + " " + csvNumber(0.25); got != "1e+21 1e-07 1500000 0.25" {
		t.Fatalf("csv numbers: %s", got)
	}
}
