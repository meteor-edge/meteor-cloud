package rules

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"meteorcloud/dataplane/internal/envelope"
	"meteorcloud/dataplane/internal/rules/dsl"
	"meteorcloud/dataplane/internal/rules/engine"
	"meteorcloud/dataplane/internal/rules/state"
)

func TestProcessorConvertsEnvelopeAndEvaluates(t *testing.T) {
	store := state.NewMemory()
	e := engine.New(engine.Config{CommitLinger: time.Millisecond}, store, nil, nil, nil)
	defer e.Close()
	e.Apply(engine.CompileSnapshot(&engine.Snapshot{
		Devices: []engine.Device{{ID: "dev-1", OrganizationID: "org-1"}},
		Rules: []engine.RuleRecord{{ID: "r1", OrganizationID: "org-1", Version: 1, Definition: json.RawMessage(
			`{"schema_version":1,"name":"Hot","scope":{"type":"organization"},"condition":{"type":"comparison","field":"sensors.temp","operator":"gt","value":80}}`)}},
	}, dsl.DefaultLimits()))
	p := &Processor{Engine: e}
	ev := &envelope.Event{ID: "ev-1", SchemaVersion: 1, Kind: envelope.KindTelemetry, Stream: dsl.DefaultStream,
		OrganizationID: "org-1", DeviceID: "dev-1", Time: time.Now(), Data: json.RawMessage(`{"sensors":{"temp":85}}`)}
	if err := p.Handle(context.Background(), ev); err != nil {
		t.Fatal(err)
	}
	if len(store.Outbox()) != 1 {
		t.Fatal("nested payload field evaluated")
	}
	bad := *ev
	bad.ID, bad.Data = "ev-2", json.RawMessage(`[1,2]`)
	if err := p.Handle(context.Background(), &bad); !errors.Is(err, engine.ErrPermanent) {
		t.Fatalf("malformed payload is permanent: %v", err)
	}
	app := *ev
	app.DeviceID = ""
	if err := p.Handle(context.Background(), &app); err != nil {
		t.Fatal(err)
	}
}

func TestProcessorSkipsUnusedAppStreamsAndLimitsOrganizations(t *testing.T) {
	store := state.NewMemory()
	e := engine.New(engine.Config{CommitLinger: time.Millisecond}, store, nil, nil, nil)
	defer e.Close()
	e.Apply(engine.CompileSnapshot(&engine.Snapshot{
		Devices: []engine.Device{{ID: "dev-1", OrganizationID: "org-1"}},
		Rules: []engine.RuleRecord{{ID: "r1", OrganizationID: "org-1", Version: 1, Definition: json.RawMessage(
			`{"schema_version":1,"name":"Hot","scope":{"type":"organization","application_id":"app-1"},"source":{"streams":["heat"]},
			  "condition":{"type":"comparison","field":"t","operator":"gt","value":80}}`)}},
	}, dsl.DefaultLimits()))
	lim := NewOrgLimiter(1, 2)
	now := time.Unix(0, 0)
	lim.now = func() time.Time { return now }
	p := &Processor{Engine: e, AppLimit: lim}
	ev := func(id, stream, data string) *envelope.Event {
		return &envelope.Event{ID: id, SchemaVersion: 1, Kind: envelope.KindTelemetry, Stream: stream, OrganizationID: "org-1",
			DeviceID: "dev-1", ApplicationID: "app-1", Time: time.Unix(100, 0), ReceivedAt: time.Now(), Data: json.RawMessage(data)}
	}
	// A stream no rule reads is skipped before decoding: even a malformed payload is fine.
	if err := p.Handle(context.Background(), ev("u1", "unused", `[1]`)); err != nil {
		t.Fatalf("unused stream: %v", err)
	}
	// Burst of 2, then the organization is over its limit: acknowledged, not evaluated.
	for i, id := range []string{"a1", "a2", "a3"} {
		if err := p.Handle(context.Background(), ev(id, "heat", `{"t":90}`)); err != nil {
			t.Fatalf("event %d: %v", i, err)
		}
	}
	if n := len(store.Outbox()); n != 1 {
		t.Fatalf("outbox %d, want 1 firing", n)
	}
	c, _ := store.LoadCursor(context.Background(), "dev-1")
	if c == nil || !c.SeenFrom("app-1", "a2") || c.SeenFrom("app-1", "a3") {
		t.Fatalf("a3 must have been dropped by the limit: %+v", c)
	}
	// A backlog (received long ago, the processor was down) is not limited.
	old := ev("b1", "heat", `{"t":10}`)
	old.ReceivedAt = time.Now().Add(-time.Hour)
	if err := p.Handle(context.Background(), old); err != nil {
		t.Fatal(err)
	}
	if c, _ := store.LoadCursor(context.Background(), "dev-1"); !c.SeenFrom("app-1", "b1") {
		t.Fatal("backlog event must be evaluated")
	}
	now = now.Add(time.Second) // one token back
	if !lim.Allow("org-1") || lim.Allow("org-1") || !lim.Allow("org-2") {
		t.Fatal("token bucket")
	}
	if NewOrgLimiter(0, 10) != nil {
		t.Fatal("0 means no limit")
	}
}
