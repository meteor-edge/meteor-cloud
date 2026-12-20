package meteorcloud_test

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	meteorcloud "github.com/meteor-edge/meteor-cloud/sdk/go"
	"github.com/meteor-edge/meteor-cloud/sdk/go/internal/testplane"
)

func startPlane(t *testing.T) *testplane.Plane {
	p := testplane.Start(t)
	p.AddApp("meter", testplane.Permissions{Publish: []string{"energy.**", "heating.**"}, Subscribe: []string{"energy.**"},
		Read: []string{"energy.**", "heating.**"}, ReceiveCommands: true})
	p.AddApp("dashboard", testplane.Permissions{Subscribe: []string{"energy.**"}, Read: []string{"energy.**", "heating.**"},
		SendCommands: []string{"meter"}})
	return p
}

func newClient(t *testing.T, cfg meteorcloud.Config) *meteorcloud.Client {
	t.Helper()
	if cfg.RetryTime == 0 {
		cfg.RetryTime = 5 * time.Second
	}
	c, err := meteorcloud.New(cfg)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.Close() })
	return c
}

func TestIntegrationPublishQueryAggregate(t *testing.T) {
	p := startPlane(t)
	ctx := context.Background()
	meter := newClient(t, meteorcloud.Config{Endpoint: p.Endpoint, Token: p.Token("meter", "dev-1")})
	dash := newClient(t, meteorcloud.Config{Endpoint: p.Endpoint, Token: p.Token("dashboard", "")})

	me, err := meter.Whoami(ctx)
	if err != nil || me.Application != "meter" || me.DeviceID != "dev-1" || me.OrganizationID != testplane.Org ||
		!me.Permissions.ReceiveCommands {
		t.Fatalf("whoami %+v %v", me, err)
	}

	base := time.Now().UTC().Add(-10 * time.Minute).Truncate(time.Second)
	for i := 0; i < 5; i++ {
		res, err := meter.Telemetry.PublishMessage(ctx, "energy.metrics", meteorcloud.Message{
			Data: map[string]any{"power": 1000 + i*100, "phase": "l1"}, Time: base.Add(time.Duration(i) * time.Minute),
			Seq: meteorcloud.Seq(int64(i))})
		if err != nil || !res.OK() {
			t.Fatalf("publish %d: %+v %v", i, res, err)
		}
	}
	page, err := dash.Telemetry.Query(ctx, "energy.metrics", meteorcloud.QueryOptions{Limit: 3})
	if err != nil || len(page.Events) != 3 || page.NextCursor == "" {
		t.Fatalf("page %+v %v", page, err)
	}
	first := page.Events[0]
	var data struct{ Power int }
	_ = first.Decode(&data)
	if data.Power != 1000 || first.Application != "meter" || first.DeviceID != "dev-1" || !first.Time.Equal(base) || *first.Seq != 0 {
		t.Fatalf("first event %+v", first)
	}
	rest, err := dash.Telemetry.Query(ctx, "energy.metrics", meteorcloud.QueryOptions{Limit: 3, Cursor: page.NextCursor})
	if err != nil || len(rest.Events) != 2 || rest.NextCursor != "" {
		t.Fatalf("rest %+v %v", rest, err)
	}
	n := 0
	for _, err := range dash.Telemetry.QueryAll(ctx, "energy.metrics", meteorcloud.QueryOptions{Limit: 2}) {
		if err != nil {
			t.Fatal(err)
		}
		n++
	}
	if n != 5 {
		t.Fatalf("query all: %d", n)
	}
	if got, _ := dash.Telemetry.Query(ctx, "energy.metrics", meteorcloud.QueryOptions{Where: map[string]any{"phase": "l2"}}); len(got.Events) != 0 {
		t.Fatal("where filter")
	}
	window, _ := dash.Telemetry.Query(ctx, "energy.metrics", meteorcloud.QueryOptions{Start: base.Add(time.Minute), End: base.Add(3 * time.Minute)})
	if len(window.Events) != 2 {
		t.Fatalf("window: %d events", len(window.Events))
	}
	buckets, err := dash.Telemetry.Aggregate(ctx, "energy.metrics", meteorcloud.AggregateOptions{
		Field: "power", Function: "sum", Bucket: "1d", Start: base.Add(-time.Hour), End: base.Add(time.Hour)})
	if err != nil {
		t.Fatal(err)
	}
	total, count := 0.0, int64(0)
	for _, b := range buckets {
		if b.Value != nil {
			total += *b.Value
		}
		count += b.Count
	}
	if total != 6000 || count != 5 {
		t.Fatalf("sum %v over %d events", total, count)
	}

	// The same id again is a duplicate; the stored one is kept.
	res, err := meter.Telemetry.PublishMessage(ctx, "energy.metrics", meteorcloud.Message{ID: "fixed-1", Data: map[string]int{"power": 1}})
	if err != nil || res.Status == "duplicate" {
		t.Fatalf("first: %+v %v", res, err)
	}
	if res, _ = meter.Telemetry.PublishMessage(ctx, "energy.metrics", meteorcloud.Message{ID: "fixed-1", Data: map[string]int{"power": 2}}); res.Status != "duplicate" {
		t.Fatalf("second: %+v", res)
	}

	// Refusals keep their kinds.
	if _, err := meter.Telemetry.Publish(ctx, "billing.x", map[string]int{"a": 1}); !errors.Is(err, meteorcloud.ErrPublish) {
		t.Fatalf("forbidden publish: %v", err)
	}
	if _, err := dash.Telemetry.Query(ctx, "billing.x", meteorcloud.QueryOptions{}); !errors.Is(err, meteorcloud.ErrPermission) {
		t.Fatalf("forbidden query: %v", err)
	}
	if _, err := dash.Telemetry.Aggregate(ctx, "energy.metrics", meteorcloud.AggregateOptions{Field: "power", Bucket: "soon"}); !errors.Is(err, meteorcloud.ErrValidation) {
		t.Fatalf("bad bucket: %v", err)
	}
}

func TestIntegrationPublishManyAndKinds(t *testing.T) {
	p := startPlane(t)
	ctx := context.Background()
	meter := newClient(t, meteorcloud.Config{Endpoint: p.Endpoint, Token: p.Token("meter", "dev-1")})
	msgs := make([]meteorcloud.Message, 501)
	for i := range msgs {
		msgs[i] = meteorcloud.Message{Data: map[string]int{"i": i}}
	}
	results, err := meter.Telemetry.PublishMany(ctx, "heating.metrics", msgs)
	if err != nil || len(results) != 501 {
		t.Fatalf("%d results %v", len(results), err)
	}
	for _, r := range results {
		if !r.OK() {
			t.Fatalf("result %+v", r)
		}
	}
	if _, err := meter.Events.PublishMessage(ctx, "heating.metrics", meteorcloud.Message{Data: map[string]string{"e": "x"}, Type: "door_open"}); err != nil {
		t.Fatal(err)
	}
	events, _ := meter.Events.Query(ctx, "heating.metrics", meteorcloud.QueryOptions{})
	if len(events.Events) != 1 || events.Events[0].Type != "door_open" || events.Events[0].Kind != "event" {
		t.Fatalf("events %+v", events.Events)
	}
	n := 0
	for _, err := range meter.Telemetry.QueryAll(ctx, "heating.metrics", meteorcloud.QueryOptions{Limit: 200}) {
		if err != nil {
			t.Fatal(err)
		}
		n++
	}
	if n != 501 {
		t.Fatalf("telemetry: %d", n)
	}
}

func TestIntegrationTokenFileRotationAndRevocation(t *testing.T) {
	p := startPlane(t)
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "token")
	write := func(token string) {
		if err := os.WriteFile(path+".tmp", []byte(token+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(path+".tmp", path); err != nil {
			t.Fatal(err)
		}
	}
	first := p.Token("meter", "dev-1")
	write(first)
	c := newClient(t, meteorcloud.Config{Endpoint: p.Endpoint, TokenFile: path, RetryTime: 2 * time.Second})
	if _, err := c.Telemetry.Publish(ctx, "energy.metrics", map[string]int{"n": 1}); err != nil {
		t.Fatal(err)
	}
	second := p.Token("meter", "dev-1")
	write(second)
	p.Revoke(first)
	if _, err := c.Telemetry.Publish(ctx, "energy.metrics", map[string]int{"n": 2}); err != nil {
		t.Fatalf("after rotation: %v", err)
	}
	os.Remove(path)
	if _, err := c.Telemetry.Publish(ctx, "energy.metrics", map[string]int{"n": 3}); err != nil {
		t.Fatalf("while the file is replaced: %v", err)
	}
	p.Revoke(second)
	if _, err := c.Telemetry.Publish(ctx, "energy.metrics", map[string]int{"n": 4}); !errors.Is(err, meteorcloud.ErrAuthentication) {
		t.Fatalf("revoked: %v", err)
	}
}
