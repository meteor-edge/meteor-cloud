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

func TestProcessorSkipsUnusedAppStreams(t *testing.T) {
	store := state.NewMemory()
	e := engine.New(engine.Config{CommitLinger: time.Millisecond}, store, nil, nil, nil)
	defer e.Close()
	e.Apply(engine.CompileSnapshot(&engine.Snapshot{
		Devices: []engine.Device{{ID: "dev-1", OrganizationID: "org-1"}},
		Rules: []engine.RuleRecord{{ID: "r1", OrganizationID: "org-1", Version: 1, Definition: json.RawMessage(
			`{"schema_version":1,"name":"Hot","scope":{"type":"organization","application_id":"app-1"},"source":{"streams":["heat"]},
			  "condition":{"type":"comparison","field":"t","operator":"gt","value":80}}`)}},
	}, dsl.DefaultLimits()))
	p := &Processor{Engine: e}
	ev := func(id, stream, data string) *envelope.Event {
		return &envelope.Event{ID: id, SchemaVersion: 1, Kind: envelope.KindTelemetry, Stream: stream, OrganizationID: "org-1",
			DeviceID: "dev-1", ApplicationID: "app-1", Time: time.Unix(100, 0), ReceivedAt: time.Now(), Data: json.RawMessage(data)}
	}
	// A stream no rule reads is skipped before decoding: even a malformed payload is fine.
	if err := p.Handle(context.Background(), ev("u1", "unused", `[1]`)); err != nil {
		t.Fatalf("unused stream: %v", err)
	}
	// A stream a rule reads is evaluated.
	if err := p.Handle(context.Background(), ev("a1", "heat", `{"t":90}`)); err != nil {
		t.Fatal(err)
	}
	if n := len(store.Outbox()); n != 1 {
		t.Fatalf("outbox %d, want 1 firing", n)
	}
}

// An event that only starts an application's absence rules is never decoded: even a
// payload the engine could not read starts them.
func TestProcessorStartsAppAbsenceWithoutDecoding(t *testing.T) {
	store := state.NewMemory()
	e := engine.New(engine.Config{CommitLinger: time.Millisecond}, store, nil, nil, nil)
	defer e.Close()
	e.Apply(engine.CompileSnapshot(&engine.Snapshot{
		Devices: []engine.Device{{ID: "dev-1", OrganizationID: "org-1"}, {ID: "dev-2", OrganizationID: "org-1"}},
		Rules: []engine.RuleRecord{{ID: "r1", OrganizationID: "org-1", Version: 1, Definition: json.RawMessage(
			`{"schema_version":1,"name":"Silent","scope":{"type":"organization","application_id":"app-1"},"source":{"streams":["heartbeat"]},
			  "condition":{"type":"absence","duration":"10m"}}`)},
			// Another application's rule reads the stream, so this one is decoded.
			{ID: "r2", OrganizationID: "org-1", Version: 1, Definition: json.RawMessage(
				`{"schema_version":1,"name":"Other","scope":{"type":"organization","application_id":"app-2"},"source":{"streams":["read"]},
			  "condition":{"type":"comparison","field":"v","operator":"gt","value":1}}`)}},
	}, dsl.DefaultLimits()))
	p := &Processor{Engine: e}
	bad := &envelope.Event{ID: "b1", SchemaVersion: 1, Kind: envelope.KindTelemetry, Stream: "read", OrganizationID: "org-1",
		DeviceID: "dev-2", ApplicationID: "app-1", Time: time.Now(), ReceivedAt: time.Now(), Data: json.RawMessage(`{"v":1e309}`)}
	if err := p.Handle(context.Background(), bad); !errors.Is(err, engine.ErrPermanent) {
		t.Fatalf("undecodable payload on a read stream: %v", err)
	}
	if states, _ := store.LoadStates(context.Background(), "dev-2", []string{"r1"}); states["r1"] == nil {
		t.Fatal("absence rule not started by an event that could not be decoded")
	}
	ev := &envelope.Event{ID: "d1", SchemaVersion: 1, Kind: envelope.KindTelemetry, Stream: "debug", OrganizationID: "org-1",
		DeviceID: "dev-1", ApplicationID: "app-1", Time: time.Now(), ReceivedAt: time.Now(), Data: json.RawMessage(`{"v":1e309}`)}
	if err := p.Handle(context.Background(), ev); err != nil {
		t.Fatal(err)
	}
	states, err := store.LoadStates(context.Background(), "dev-1", []string{"r1"})
	if err != nil || states["r1"] == nil {
		t.Fatalf("absence rule not started: %v %v", states, err)
	}
}
