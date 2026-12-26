package storage

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func deviceSnapshot(org, dev, id string, ts time.Time, data string) *envelope.Event {
	return appEvent(org, dev, "", "", id, DeviceMetricsStream, ts, data)
}

func catalogByName(t *testing.T, res MetricCatalogResult) map[string]CatalogMetric {
	t.Helper()
	out := map[string]CatalogMetric{}
	for _, m := range res.Metrics {
		key := m.Source + "/" + m.ApplicationID + "/" + m.Stream + "/" + m.Name
		if _, dup := out[key]; dup {
			t.Fatalf("%s is listed twice", key)
		}
		out[key] = m
	}
	return out
}

func TestMetricCatalogUnsupportedWithoutClickHouse(t *testing.T) {
	split := &Split{Store: NewMemory(), Events: NewMemory()}
	if _, err := QueryMetricCatalog(context.Background(), split, MetricCatalogQuery{}); !errors.Is(err, ErrAppMetricsUnsupported) {
		t.Fatalf("want unsupported, got %v", err)
	}
}

func TestSearchTerms(t *testing.T) {
	if got := fmt.Sprint(SearchTerms("  motor_temp  c ")); got != "[motor temp c]" {
		t.Fatal(got)
	}
	if got := SearchTerms("a b c d e f g h i j"); len(got) != 10 {
		t.Fatalf("every word counts: %v", got)
	}
}

func TestClickHouseMetricCatalog(t *testing.T) {
	ch := openTestClickHouse(t, "dataplane_metric_catalog_test")
	ctx := context.Background()
	org, other := uuid.NewString(), uuid.NewString()
	dev1, dev2 := uuid.NewString(), uuid.NewString()
	appA, appB := uuid.NewString(), uuid.NewString()
	now := time.Now().UTC().Truncate(time.Second)
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{
		deviceSnapshot(org, dev1, "s1", now.Add(-time.Hour), `{"cpu_percent":10,"temperature_c":40}`),
		deviceSnapshot(org, dev2, "s2", now.Add(-time.Minute), `{"cpu_percent":20}`),
		appEvent(org, dev1, appA, "press", "a1", "press.metrics", now.Add(-time.Hour), `{"motor_temp_c":50,"rpm":1400}`),
		appEvent(org, dev2, appA, "press", "a2", "press.metrics", now.Add(-2*time.Hour), `{"motor_temp_c":60}`),
		// The same stream and field from another app is another metric.
		appEvent(org, dev1, appB, "drill", "b1", "press.metrics", now.Add(-time.Hour), `{"motor_temp_c":1}`),
		appEvent(org, dev1, appA, "press", "old", "press.metrics", now.Add(-20*24*time.Hour), `{"gone":1}`),
		appEvent(other, uuid.NewString(), appA, "press", "x1", "press.metrics", now, `{"secret":1}`),
	}); err != nil {
		t.Fatal(err)
	}
	q := MetricCatalogQuery{OrganizationID: org, Since: now.Add(-7 * 24 * time.Hour)}
	res, err := QueryMetricCatalog(ctx, ch, q)
	if err != nil {
		t.Fatal(err)
	}
	got := catalogByName(t, res)
	if len(got) != 5 || res.More != 0 {
		t.Fatalf("catalog: %+v", res)
	}
	for _, m := range res.Metrics {
		q := q
		q.Source, q.ApplicationID = m.Source, m.ApplicationID
		some, err := QueryMetricCatalog(ctx, ch, q)
		if err != nil || len(some.Metrics) == 0 || len(some.Metrics) == len(res.Metrics) {
			t.Fatalf("only %s %q: %+v %v", m.Source, m.ApplicationID, some, err)
		}
		for _, s := range some.Metrics {
			if s.Source != m.Source || (m.ApplicationID != "" && s.ApplicationID != m.ApplicationID) {
				t.Fatalf("only %s %q: %+v", m.Source, m.ApplicationID, s)
			}
		}
	}
	temp := got["app/"+appA+"/press.metrics/motor_temp_c"]
	if temp.Devices != 2 || temp.Application != "press" || !temp.LastSeen.Equal(now.Add(-time.Hour)) {
		t.Fatalf("motor temp: %+v", temp)
	}
	if cpu := got["device///cpu_percent"]; cpu.Devices != 2 || !cpu.LastSeen.Equal(now.Add(-time.Minute)) {
		t.Fatalf("cpu: %+v", cpu)
	}
	if res.Metrics[0].Devices != 2 || res.Metrics[4].Devices != 1 {
		t.Fatalf("metrics on most devices come first: %+v", res.Metrics)
	}

	q.Search = SearchTerms("MOTOR temp press")
	if res, err = QueryMetricCatalog(ctx, ch, q); err != nil || len(res.Metrics) != 2 {
		t.Fatalf("search covers name and stream: %+v %v", res, err)
	}
	q.Search = SearchTerms("m o t o r t e m p missing")
	if res, err = QueryMetricCatalog(ctx, ch, q); err != nil || len(res.Metrics) != 0 {
		t.Fatalf("every word must match: %+v %v", res, err)
	}
	q.Search = SearchTerms("drill")
	if res, _ = QueryMetricCatalog(ctx, ch, q); len(res.Metrics) != 1 || res.Metrics[0].ApplicationID != appB {
		t.Fatalf("search covers the application: %+v", res)
	}
	q.Search = SearchTerms(`'%\`)
	if res, err = QueryMetricCatalog(ctx, ch, q); err != nil || len(res.Metrics) != 0 {
		t.Fatalf("hostile search: %+v %v", res, err)
	}
	q.Search = nil
	q.DeviceIDs = []string{dev2}
	if res, _ = QueryMetricCatalog(ctx, ch, q); len(res.Metrics) != 2 || res.Metrics[0].Devices != 1 {
		t.Fatalf("only the named device: %+v", res)
	}
	q.DeviceIDs = []string{}
	if res, err = QueryMetricCatalog(ctx, ch, q); err != nil || len(res.Metrics) != 0 {
		t.Fatalf("no devices means nothing, not everything: %+v %v", res, err)
	}
}

// Metrics stored before version 5 are added by the retention job, once, and
// metrics past their retention leave the catalog.
func TestClickHouseMetricLatestUpgradeAndExpiry(t *testing.T) {
	db := "dataplane_metric_latest_upgrade_test"
	ch := openTestClickHouse(t, db)
	ctx := context.Background()
	for _, sql := range []string{
		"DROP VIEW IF EXISTS " + db + ".metric_latest_device_mv",
		"DROP VIEW IF EXISTS " + db + ".metric_latest_app_mv",
		"DROP TABLE IF EXISTS " + db + ".metric_latest",
		"ALTER TABLE " + db + ".schema_migrations DELETE WHERE version >= 5 SETTINGS mutations_sync = 1",
		"ALTER TABLE " + db + ".retention_progress DELETE WHERE job = '" + metricLatestFillJob + "' SETTINGS mutations_sync = 1",
	} {
		if err := ch.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	org, dev, app := uuid.NewString(), uuid.NewString(), uuid.NewString()
	now := time.Now().UTC().Truncate(time.Second)
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{
		appEvent(org, dev, app, "press", "old", "press.metrics", now.Add(-80*24*time.Hour), `{"rpm":1}`),
		deviceSnapshot(org, dev, "s-old", now.Add(-3*24*time.Hour), `{"cpu_percent":5}`),
		deviceSnapshot(org, dev, "s-ahead", now.Add(4*time.Minute), `{"clock_ahead":1}`),
	}); err != nil {
		t.Fatal(err)
	}
	again := openTestClickHouse(t, db)
	if v, err := again.schemaVersion(ctx); err != nil || v != clickhouseSchemaVersion {
		t.Fatalf("version %d %v", v, err)
	}
	q := MetricCatalogQuery{OrganizationID: org, Since: now.Add(-90 * 24 * time.Hour)}
	if res, err := again.MetricCatalog(ctx, q); err != nil || len(res.Metrics) != 0 {
		t.Fatalf("nothing is copied at startup: %+v %v", res, err)
	}
	for range 2 {
		if _, err := again.Expire(ctx, DefaultRetention(), now); err != nil {
			t.Fatal(err)
		}
		if res, err := again.MetricCatalog(ctx, q); err != nil || len(res.Metrics) != 3 {
			t.Fatalf("after the retention job: %+v %v", res, err)
		}
	}
	short := DefaultRetention()
	short.AppDays = 10
	// Expiry does not wait for the history: here adding it fails.
	for _, sql := range []string{
		"ALTER TABLE " + db + ".retention_progress DELETE WHERE job = '" + metricLatestFillJob + "' SETTINGS mutations_sync = 1",
		"RENAME TABLE " + db + ".app_metrics TO " + db + ".app_metrics_away",
	} {
		if err := ch.exec(ctx, sql, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	_, err := again.Expire(ctx, short, now)
	if back := ch.exec(ctx, "RENAME TABLE "+db+".app_metrics_away TO "+db+".app_metrics", nil, nil); back != nil {
		t.Fatal(back)
	}
	if err == nil {
		t.Fatal("the failed history must be reported")
	}
	res, err := again.MetricCatalog(ctx, q)
	if err != nil || len(res.Metrics) != 2 || res.Metrics[0].Source != MetricSourceDevice || res.Metrics[1].Source != MetricSourceDevice {
		t.Fatalf("app metrics past their period leave: %+v %v", res, err)
	}
}
