package storage

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func TestMetricQueryUnsupportedWithoutClickHouse(t *testing.T) {
	ctx := context.Background()
	devs, refs := []string{uuid.NewString()}, []MetricRef{{Source: MetricSourceDevice, Name: "cpu_percent"}}
	split := &Split{Store: NewMemory(), Events: NewMemory()}
	if _, err := QueryMetrics(ctx, split, MetricsQuery{Bucket: time.Minute, DeviceIDs: devs, Metrics: refs}); !errors.Is(err, ErrAppMetricsUnsupported) {
		t.Fatalf("query: %v", err)
	}
	if _, err := QueryLatestValues(ctx, split, LatestQuery{DeviceIDs: devs, Metrics: refs}); !errors.Is(err, ErrAppMetricsUnsupported) {
		t.Fatalf("latest: %v", err)
	}
	if _, err := QueryMetrics(ctx, split, MetricsQuery{Bucket: time.Millisecond}); err == nil {
		t.Fatal("a sub-second bucket must be refused")
	}
}

func TestClickHouseMetricQuery(t *testing.T) {
	ch := openTestClickHouse(t, "dataplane_metric_query_test")
	ctx := context.Background()
	// An earlier run on this database left hours marked as rolled up.
	if err := ch.exec(ctx, "TRUNCATE TABLE "+ch.database+".retention_progress", nil, nil); err != nil {
		t.Fatal(err)
	}
	org, other, app := uuid.NewString(), uuid.NewString(), uuid.NewString()
	dev1, dev2, dev3 := "00000000"+uuid.NewString()[8:], "11111111"+uuid.NewString()[8:], uuid.NewString()
	base := time.Now().UTC().Add(-5 * time.Hour).Truncate(time.Hour)
	events := []*envelope.Event{
		// dev1 reports three times, dev2 once: combined, each counts once.
		deviceSnapshot(org, dev1, "d1", base, `{"cpu_percent":10}`),
		deviceSnapshot(org, dev1, "d2", base.Add(time.Minute), `{"cpu_percent":20}`),
		deviceSnapshot(org, dev1, "d3", base.Add(2*time.Minute), `{"cpu_percent":30}`),
		deviceSnapshot(org, dev2, "d4", base.Add(time.Minute), `{"cpu_percent":80}`),
		deviceSnapshot(org, dev3, "d5", base, `{"cpu_percent":99}`), // not asked for
		deviceSnapshot(other, dev1, "d6", base, `{"cpu_percent":99}`),
		appEvent(org, dev1, app, "press", "a1", "press.metrics", base, `{"rpm":1000}`),
		appEvent(org, dev1, app, "press", "a2", "press.metrics", base.Add(time.Hour), `{"rpm":1500}`),
		appEvent(org, dev1, uuid.NewString(), "other", "a3", "press.metrics", base, `{"rpm":1}`),
	}
	if _, err := ch.InsertEvents(ctx, events); err != nil {
		t.Fatal(err)
	}
	cpu := MetricRef{Source: MetricSourceDevice, Name: "cpu_percent"}
	rpm := MetricRef{Source: MetricSourceApp, ApplicationID: app, Stream: "press.metrics", Name: "rpm"}
	q := MetricsQuery{OrganizationID: org, DeviceIDs: []string{dev1, dev2}, Metrics: []MetricRef{cpu, rpm},
		Start: base, End: base.Add(2 * time.Hour), Bucket: time.Hour}

	check := func(step string) {
		t.Helper()
		q.Combine = false
		got, err := QueryMetrics(ctx, ch, q)
		if err != nil {
			t.Fatal(err)
		}
		if len(got) != 3 || got[0].DeviceID != dev1 || got[1].DeviceID != dev2 || got[2].Metric != 1 {
			t.Fatalf("%s: one series per metric and device with data: %+v", step, got)
		}
		if p := got[0].Points; len(p) != 1 || p[0].Avg != 20 || p[0].Min != 10 || p[0].Max != 30 || p[0].Count != 3 {
			t.Fatalf("%s: dev1 cpu: %+v", step, p)
		}
		if p := got[2].Points; len(p) != 2 || p[0].Avg != 1000 || p[1].Avg != 1500 || !p[1].Start.Equal(base.Add(time.Hour)) {
			t.Fatalf("%s: rpm: %+v", step, p)
		}
		q.Combine = true
		if got, err = QueryMetrics(ctx, ch, q); err != nil || len(got) != 2 {
			t.Fatalf("%s: combined: %+v %v", step, got, err)
		}
		if p := got[0].Points; got[0].DeviceID != "" || len(p) != 1 || p[0].Avg != 50 || p[0].Min != 10 || p[0].Max != 80 || p[0].Count != 4 {
			t.Fatalf("%s: combined cpu: %+v", step, got[0])
		}
	}
	check("raw")
	if _, err := ch.rollup(ctx, time.Now().UTC()); err != nil {
		t.Fatal(err)
	}
	if rolled, err := ch.rolledUntil(ctx); err != nil || rolled.Before(base.Add(time.Hour)) {
		t.Fatalf("nothing was rolled up: %s %v", rolled, err)
	}
	check("hourly") // the same answer from device_metrics_1h
	// Copies that have not merged must not skew the average.
	if err := ch.exec(ctx, "INSERT INTO "+ch.database+".app_metrics ("+appMetricsColumns+") SELECT "+appMetricsColumns+
		" FROM "+ch.database+".app_metrics", nil, nil); err != nil {
		t.Fatal(err)
	}
	check("copies")

	latest, err := QueryLatestValues(ctx, ch, LatestQuery{OrganizationID: org, DeviceIDs: []string{dev1, dev2}, Metrics: []MetricRef{cpu, rpm}, Since: base})
	if err != nil || len(latest) != 3 {
		t.Fatalf("latest: %+v %v", latest, err)
	}
	if latest[0].Value != 30 || !latest[0].At.Equal(base.Add(2*time.Minute)) || latest[1].Value != 80 || latest[2].Value != 1500 || latest[2].Metric != 1 {
		t.Fatalf("latest: %+v", latest)
	}
	// An older message that arrives late does not replace the newest value.
	if _, err := ch.InsertEvents(ctx, []*envelope.Event{deviceSnapshot(org, dev1, "late", base.Add(time.Second), `{"cpu_percent":1}`)}); err != nil {
		t.Fatal(err)
	}
	latest, err = QueryLatestValues(ctx, ch, LatestQuery{OrganizationID: org, DeviceIDs: []string{dev1, dev2}, Metrics: []MetricRef{cpu},
		Since: base.Add(90 * time.Second)})
	if err != nil || len(latest) != 1 || latest[0].Value != 30 {
		t.Fatalf("latest since: %+v %v", latest, err)
	}
	if got, err := QueryMetrics(ctx, ch, MetricsQuery{OrganizationID: org, Metrics: q.Metrics, Start: q.Start, End: q.End, Bucket: q.Bucket}); err != nil || len(got) != 0 {
		t.Fatalf("no devices means nothing: %+v %v", got, err)
	}
	// The most devices the API accepts still fits one request.
	q.DeviceIDs = make([]string, 5000)
	for i := range q.DeviceIDs {
		q.DeviceIDs[i] = uuid.NewString()
	}
	q.DeviceIDs[4999] = dev1
	if got, err := QueryMetrics(ctx, ch, q); err != nil || len(got) != 2 {
		t.Fatalf("5000 devices: %+v %v", got, err)
	}
	if got, err := QueryLatestValues(ctx, ch, LatestQuery{OrganizationID: org, DeviceIDs: q.DeviceIDs, Metrics: q.Metrics, Since: base}); err != nil || len(got) != 2 {
		t.Fatalf("5000 devices, latest: %+v %v", got, err)
	}
	if got, err := QueryMetricCatalog(ctx, ch, MetricCatalogQuery{OrganizationID: org, DeviceIDs: q.DeviceIDs, Since: base}); err != nil || len(got.Metrics) != 3 {
		t.Fatalf("5000 devices, catalog: %+v %v", got, err)
	}
}
