package integration

import (
	"context"
	"encoding/json"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/prometheus/client_golang/prometheus"

	"meteorcloud/dataplane/internal/appevents"
	"meteorcloud/dataplane/internal/envelope"
	"meteorcloud/dataplane/internal/natsjs"
	"meteorcloud/dataplane/internal/natstest"
	"meteorcloud/dataplane/internal/storage"
)

// memOutbox stands in for the PostgreSQL outbox (tested in internal/storage).
type memOutbox struct {
	mu      sync.Mutex
	entries []storage.OutboxEntry
}

func (o *memOutbox) AddOutbox(_ context.Context, e []storage.OutboxEntry) error {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.entries = append(o.entries, e...)
	return nil
}

func (o *memOutbox) RelayOutbox(ctx context.Context, limit int, publish func(context.Context, storage.OutboxEntry) error) (int, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	n := 0
	for len(o.entries) > 0 && n < limit {
		if err := publish(ctx, o.entries[0]); err != nil {
			return n, err
		}
		o.entries, n = o.entries[1:], n+1
	}
	return n, nil
}

func (o *memOutbox) OutboxDepth(context.Context) (int64, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	return int64(len(o.entries)), nil
}

func appEv(id string) *envelope.Event {
	return &envelope.Event{ID: id, SchemaVersion: 1, Kind: "telemetry", Stream: "heating.metrics", OrganizationID: orgA,
		ApplicationID: "app-heating", DeviceID: devA, Time: time.Now().UTC(), ReceivedAt: time.Now().UTC(),
		Data: json.RawMessage(`{"temperature_c":21.5,"power_w":1800}`)}
}

// App events land on app.v1.<org>.<device>; the rule processor's stream sees them,
// clickhouse-writer's filter does not (the data API stored them already). While NATS
// is down they wait in the outbox, and the relay publishes them once it is back.
func TestAppEventsReachJetStreamAndSurviveAnOutage(t *testing.T) {
	srv := natstest.Start(t)
	_, js := srv.Connect(t, nats.MaxReconnects(-1), nats.ReconnectWait(50*time.Millisecond))
	stream := ensureStream(t, js, streamConfig())
	nm := natsjs.NewMetrics(prometheus.NewRegistry())
	box := &memOutbox{}
	fwd := &appevents.Forwarder{Publisher: &natsjs.Publisher{JS: js, Stream: natsjs.DefaultStream, Metrics: nm, IDPrefix: appevents.MsgIDPrefix},
		Outbox: box, Log: quiet, Timeout: 500 * time.Millisecond}
	ctx := context.Background()

	if err := fwd.Forward(ctx, []*envelope.Event{appEv("e1"), appEv("e1")}); err != nil {
		t.Fatal(err)
	}
	msg, err := stream.GetLastMsgForSubject(ctx, "app.v1.>")
	if err != nil {
		t.Fatal(err)
	}
	if msg.Subject != "app.v1."+orgA+"."+devA || msg.Header.Get(natsjs.HeaderOrganization) != orgA {
		t.Fatalf("subject %s headers %v", msg.Subject, msg.Header)
	}
	var got envelope.Event
	if err := json.Unmarshal(msg.Data, &got); err != nil || got.ApplicationID != "app-heating" || got.Stream != "heating.metrics" {
		t.Fatalf("body %s (%v)", msg.Data, err)
	}
	if si, _ := stream.Info(ctx); si.State.Msgs != 1 {
		t.Fatalf("stream holds %d messages, want 1 (same event id is published once)", si.State.Msgs)
	}

	// clickhouse-writer and the rule processor (until it reads app events) filter on
	// the device subjects only.
	writer, err := natsjs.EnsureConsumer(ctx, js, natsjs.ConsumerConfig{Stream: natsjs.DefaultStream, Durable: "clickhouse-writer",
		FilterSubjects: natsjs.DeviceSubjects, AckWait: 5 * time.Second, MaxDeliver: -1, MaxAckPending: 100})
	if err != nil {
		t.Fatal(err)
	}
	if ci := info(t, writer); ci.NumPending != 0 {
		t.Fatalf("clickhouse-writer would receive %d app events", ci.NumPending)
	}

	// NATS down: the write still succeeds, the event waits in the outbox.
	srv.Stop()
	if err := fwd.Forward(ctx, []*envelope.Event{appEv("e2")}); err != nil {
		t.Fatalf("a NATS outage must not fail the write: %v", err)
	}
	if d, _ := box.OutboxDepth(ctx); d != 1 {
		t.Fatalf("outbox depth %d", d)
	}
	srv.Restart()
	rctx, cancel := context.WithCancel(ctx)
	defer cancel()
	go fwd.Relay(rctx, 50*time.Millisecond)
	eventually(t, "outbox relayed after NATS came back", func() bool {
		d, _ := box.OutboxDepth(ctx)
		return d == 0
	})
	msg, err = stream.GetLastMsgForSubject(ctx, "app.v1.>")
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(msg.Data, &got); err != nil || got.ID != "e2" {
		t.Fatalf("last app event %s", msg.Data)
	}
}

// Platform streams and cloud instances are never published on app.v1.
func TestOnlyDeviceAppEventsArePublished(t *testing.T) {
	srv := natstest.Start(t)
	_, js := srv.Connect(t)
	stream := ensureStream(t, js, streamConfig())
	fwd := &appevents.Forwarder{Publisher: &natsjs.Publisher{JS: js, Stream: natsjs.DefaultStream,
		Metrics: natsjs.NewMetrics(prometheus.NewRegistry())}}
	platform, cloud := appEv("p"), appEv("c")
	platform.Stream = "meteor.device.metrics"
	cloud.DeviceID = ""
	if err := fwd.Forward(context.Background(), []*envelope.Event{platform, cloud}); err != nil {
		t.Fatal(err)
	}
	if si, _ := stream.Info(context.Background()); si.State.Msgs != 0 {
		t.Fatalf("stream holds %d messages", si.State.Msgs)
	}
}

// An app event and a device event with the same id are both kept: their message
// ids differ, so the duplicate window does not drop the app event.
func TestAppEventIDsDoNotCollideWithDeviceEvents(t *testing.T) {
	srv := natstest.Start(t)
	_, js := srv.Connect(t)
	stream := ensureStream(t, js, streamConfig())
	nm := natsjs.NewMetrics(prometheus.NewRegistry())
	device := &natsjs.Publisher{JS: js, Stream: natsjs.DefaultStream, Metrics: nm}
	app := &natsjs.Publisher{JS: js, Stream: natsjs.DefaultStream, Metrics: nm, IDPrefix: appevents.MsgIDPrefix}
	ctx := context.Background()
	if _, err := device.Publish(ctx, "telemetry.v1."+orgA+"."+devA, appEv("same")); err != nil {
		t.Fatal(err)
	}
	dup, err := app.Publish(ctx, "app.v1."+orgA+"."+devA, appEv("same"))
	if err != nil || dup {
		t.Fatalf("dup=%v err=%v", dup, err)
	}
	if si, _ := stream.Info(ctx); si.State.Msgs != 2 {
		t.Fatalf("stream holds %d messages, want 2", si.State.Msgs)
	}
}
