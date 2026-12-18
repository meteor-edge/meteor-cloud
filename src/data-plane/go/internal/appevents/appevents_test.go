package appevents

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"meteorcloud/dataplane/internal/envelope"
	"meteorcloud/dataplane/internal/storage"
)

type fakePublisher struct {
	mu       sync.Mutex
	fail     map[string]bool // by event id
	refuse   map[string]bool // by event id: permanent error
	down     bool
	calls    int
	subjects map[string]string // event id -> subject
}

func (p *fakePublisher) Publish(_ context.Context, subject string, ev *envelope.Event) (bool, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.calls++
	if p.refuse[ev.ID] {
		return false, fmt.Errorf("nats: %w", &jetstream.APIError{Code: 400, ErrorCode: 10054, Description: "message size exceeds maximum allowed"})
	}
	if p.down || p.fail[ev.ID] {
		return false, errors.New("no responders")
	}
	if p.subjects == nil {
		p.subjects = map[string]string{}
	}
	p.subjects[ev.ID] = subject
	return false, nil
}

type fakeOutbox struct {
	mu      sync.Mutex
	entries []storage.OutboxEntry
	addErr  error
}

func (o *fakeOutbox) AddOutbox(_ context.Context, e []storage.OutboxEntry) error {
	if o.addErr != nil {
		return o.addErr
	}
	o.mu.Lock()
	defer o.mu.Unlock()
	o.entries = append(o.entries, e...)
	return nil
}

func (o *fakeOutbox) RelayOutbox(ctx context.Context, limit int, publish func(context.Context, storage.OutboxEntry) error) (int, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	n := 0
	for len(o.entries) > 0 && n < limit {
		if err := publish(ctx, o.entries[0]); err != nil {
			return n, err
		}
		o.entries = o.entries[1:]
		n++
	}
	return n, nil
}

func (o *fakeOutbox) OutboxDepth(context.Context) (int64, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	return int64(len(o.entries)), nil
}

type counts struct {
	mu    sync.Mutex
	m     map[string]int
	depth int64
}

func (c *counts) AppEventsForwarded(result string, n int) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.m == nil {
		c.m = map[string]int{}
	}
	c.m[result] += n
}
func (c *counts) AppEventsOutbox(d int64) { c.depth = d }

func appEvent(id string) *envelope.Event {
	return &envelope.Event{ID: id, OrganizationID: "org1", DeviceID: "dev1", ApplicationID: "app1", Stream: "heating.metrics"}
}

func TestEligible(t *testing.T) {
	cases := []struct {
		name string
		mod  func(*envelope.Event)
		want bool
	}{
		{"app event from a device", func(*envelope.Event) {}, true},
		{"cloud instance (no device)", func(e *envelope.Event) { e.DeviceID = "" }, false},
		{"no application", func(e *envelope.Event) { e.ApplicationID = "" }, false},
		{"no organization", func(e *envelope.Event) { e.OrganizationID = "" }, false},
		{"platform stream", func(e *envelope.Event) { e.Stream = "meteor.device.metrics" }, false},
		{"platform root", func(e *envelope.Event) { e.Stream = "meteor" }, false},
		{"meteorite is not platform", func(e *envelope.Event) { e.Stream = "meteorite.x" }, true},
		{"device id with dot", func(e *envelope.Event) { e.DeviceID = "a.b" }, false},
		{"device id wildcard", func(e *envelope.Event) { e.DeviceID = ">" }, false},
		{"org id with star", func(e *envelope.Event) { e.OrganizationID = "o*" }, false},
		{"device id with space", func(e *envelope.Event) { e.DeviceID = "a b" }, false},
	}
	for _, c := range cases {
		ev := appEvent("e1")
		c.mod(ev)
		if got := Eligible(ev); got != c.want {
			t.Errorf("%s: Eligible = %v, want %v", c.name, got, c.want)
		}
	}
	if s := Subject(appEvent("e1")); s != "app.v1.org1.dev1" {
		t.Fatalf("subject %q", s)
	}
}

func TestForwardPublishesEligibleOnly(t *testing.T) {
	pub, box, obs := &fakePublisher{}, &fakeOutbox{}, &counts{}
	f := &Forwarder{Publisher: pub, Outbox: box, Observer: obs}
	cloud := appEvent("cloud")
	cloud.DeviceID = ""
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("a"), cloud, appEvent("b")}); err != nil {
		t.Fatal(err)
	}
	if len(pub.subjects) != 2 || pub.subjects["a"] != "app.v1.org1.dev1" || pub.subjects["cloud"] != "" {
		t.Fatalf("published %v", pub.subjects)
	}
	if obs.m["published"] != 2 || len(box.entries) != 0 {
		t.Fatalf("counts %v, outbox %d", obs.m, len(box.entries))
	}
}

func TestForwardFallsBackToOutboxAndRelays(t *testing.T) {
	pub := &fakePublisher{fail: map[string]bool{"b": true}}
	box, obs := &fakeOutbox{}, &counts{}
	f := &Forwarder{Publisher: pub, Outbox: box, Observer: obs}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("a"), appEvent("b")}); err != nil {
		t.Fatalf("a publish failure with an outbox must not fail the write: %v", err)
	}
	if len(box.entries) != 1 || box.entries[0].Event.ID != "b" || box.entries[0].Subject != "app.v1.org1.dev1" {
		t.Fatalf("outbox %+v", box.entries)
	}
	if obs.m["published"] != 1 || obs.m["outbox"] != 1 {
		t.Fatalf("counts %v", obs.m)
	}

	// Still down: the entry stays.
	f.relayOnce(context.Background())
	if len(box.entries) != 1 || obs.depth != 1 {
		t.Fatalf("outbox %d depth %d", len(box.entries), obs.depth)
	}
	pub.mu.Lock()
	pub.fail = nil
	pub.mu.Unlock()
	f.relayOnce(context.Background())
	if len(box.entries) != 0 || obs.depth != 0 || obs.m["relayed"] != 1 || pub.subjects["b"] == "" {
		t.Fatalf("after relay: outbox %d depth %d counts %v", len(box.entries), obs.depth, obs.m)
	}
}

func TestForwardErrorsWhenNothingKeepsTheEvent(t *testing.T) {
	pub := &fakePublisher{down: true}
	obs := &counts{}
	if err := (&Forwarder{Publisher: pub, Observer: obs}).Forward(context.Background(), []*envelope.Event{appEvent("a")}); err == nil {
		t.Fatal("no outbox: want an error so the sender retries")
	}
	box := &fakeOutbox{addErr: errors.New("db down")}
	if err := (&Forwarder{Publisher: pub, Outbox: box, Observer: obs}).Forward(context.Background(), []*envelope.Event{appEvent("a")}); err == nil {
		t.Fatal("outbox failed: want an error")
	}
	if obs.m["failed"] != 2 {
		t.Fatalf("counts %v", obs.m)
	}
}

func TestRelayWithoutOutboxReturns(t *testing.T) {
	(&Forwarder{Publisher: &fakePublisher{}}).Relay(context.Background(), 0) // must not block
}

func TestOfflineGoesStraightToOutbox(t *testing.T) {
	pub, box := &fakePublisher{}, &fakeOutbox{}
	f := &Forwarder{Publisher: pub, Outbox: box, Connected: func() bool { return false }}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("a")}); err != nil {
		t.Fatal(err)
	}
	if len(pub.subjects) != 0 || len(box.entries) != 1 {
		t.Fatalf("published %v outbox %d", pub.subjects, len(box.entries))
	}
	// Without an outbox, still try: the publish may succeed after a reconnect.
	f = &Forwarder{Publisher: pub, Connected: func() bool { return false }}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("b")}); err != nil || pub.subjects["b"] == "" {
		t.Fatalf("err %v published %v", err, pub.subjects)
	}
}

func TestPermanentErrors(t *testing.T) {
	if !Permanent(nats.ErrMaxPayload) || !Permanent(fmt.Errorf("x: %w", &jetstream.APIError{Code: 400})) {
		t.Fatal("max payload and 4xx are permanent")
	}
	if Permanent(&jetstream.APIError{Code: 503}) || Permanent(context.DeadlineExceeded) || Permanent(nats.ErrNoResponders) {
		t.Fatal("5xx, timeouts and no responders heal")
	}
}

func TestRefusedEventsAreNotKeptAndDoNotBlockTheOutbox(t *testing.T) {
	pub := &fakePublisher{refuse: map[string]bool{"big": true}}
	box, obs := &fakeOutbox{}, &counts{}
	f := &Forwarder{Publisher: pub, Outbox: box, Observer: obs}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("big"), appEvent("a")}); err != nil {
		t.Fatal(err)
	}
	if len(box.entries) != 0 || obs.m["refused"] != 1 || obs.m["published"] != 1 {
		t.Fatalf("outbox %d counts %v", len(box.entries), obs.m)
	}
	// One in the outbox already (e.g. kept during an outage): dropped, the rest go on.
	box.entries = []storage.OutboxEntry{{Subject: "app.v1.org1.dev1", Event: appEvent("big")}, {Subject: "app.v1.org1.dev1", Event: appEvent("b")}}
	f.relayOnce(context.Background())
	if len(box.entries) != 0 || obs.m["relayed"] != 1 || obs.m["refused"] != 2 || pub.subjects["b"] == "" {
		t.Fatalf("outbox %d counts %v", len(box.entries), obs.m)
	}
}

func TestCooldownSkipsPublishingAfterAFailure(t *testing.T) {
	pub := &fakePublisher{down: true}
	box := &fakeOutbox{}
	f := &Forwarder{Publisher: pub, Outbox: box, Cooldown: time.Hour}
	_ = f.Forward(context.Background(), []*envelope.Event{appEvent("a")})
	calls := pub.calls
	_ = f.Forward(context.Background(), []*envelope.Event{appEvent("b")})
	if pub.calls != calls || len(box.entries) != 2 {
		t.Fatalf("published during the cooldown: calls %d->%d, outbox %d", calls, pub.calls, len(box.entries))
	}
	// The relay gets through: publishing resumes at once.
	pub.mu.Lock()
	pub.down = false
	pub.mu.Unlock()
	f.relayOnce(context.Background())
	_ = f.Forward(context.Background(), []*envelope.Event{appEvent("c")})
	if pub.subjects["c"] == "" || len(box.entries) != 0 {
		t.Fatalf("after relay: %v outbox %d", pub.subjects, len(box.entries))
	}
}

func TestOutboxLimit(t *testing.T) {
	pub := &fakePublisher{down: true}
	box, obs := &fakeOutbox{}, &counts{}
	f := &Forwarder{Publisher: pub, Outbox: box, Observer: obs, MaxOutbox: 2}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("a"), appEvent("b")}); err != nil {
		t.Fatal(err)
	}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("c")}); err == nil {
		t.Fatal("a full outbox must report the drop")
	}
	if len(box.entries) != 2 || obs.m["dropped"] != 1 {
		t.Fatalf("outbox %d counts %v", len(box.entries), obs.m)
	}
}

func TestDuplicatesAreCountedApart(t *testing.T) {
	obs := &counts{}
	f := &Forwarder{Publisher: dupPublisher{}, Observer: obs}
	if err := f.Forward(context.Background(), []*envelope.Event{appEvent("a")}); err != nil {
		t.Fatal(err)
	}
	if obs.m["duplicate"] != 1 || obs.m["published"] != 0 {
		t.Fatalf("counts %v", obs.m)
	}
}

type dupPublisher struct{}

func (dupPublisher) Publish(context.Context, string, *envelope.Event) (bool, error) { return true, nil }
