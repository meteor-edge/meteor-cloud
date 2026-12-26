package bridge

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"meteorcloud/bridge/internal/profile"
	"meteorcloud/bridge/internal/spool"
	"meteorcloud/bridge/internal/uplink"
)

// fakeAPI behaves like the data API: first write of an id wins, later ones are duplicates.
type fakeAPI struct {
	mu      sync.Mutex
	stored  map[string]json.RawMessage
	down    bool
	reject  string // ids containing this are rejected
	batches int
	tooBig  bool // refuse batches of more than one message as a whole
}

func (f *fakeAPI) Send(_ context.Context, msgs []json.RawMessage) ([]uplink.Result, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.batches++
	if f.down {
		return nil, &uplink.RetryError{After: time.Millisecond, Reason: "down"}
	}
	if f.tooBig && len(msgs) > 1 {
		return nil, &uplink.BatchError{Status: 413, Code: "batch_too_large"}
	}
	if f.stored == nil {
		f.stored = map[string]json.RawMessage{}
	}
	out := make([]uplink.Result, len(msgs))
	for i, m := range msgs {
		var head struct{ ID string }
		_ = json.Unmarshal(m, &head)
		switch {
		case f.reject != "" && strings.Contains(string(m), f.reject):
			out[i] = uplink.Result{Index: i, ID: head.ID, Status: uplink.Rejected}
		case f.stored[head.ID] != nil:
			out[i] = uplink.Result{Index: i, ID: head.ID, Status: uplink.Duplicate}
		default:
			f.stored[head.ID] = m
			out[i] = uplink.Result{Index: i, ID: head.ID, Status: uplink.Stored}
		}
	}
	return out, nil
}

func (f *fakeAPI) count() int { f.mu.Lock(); defer f.mu.Unlock(); return len(f.stored) }

func newBridge(t *testing.T, api *fakeAPI) (*Bridge, string) {
	t.Helper()
	dir := t.TempDir()
	sp, err := spool.Open(filepath.Join(dir, "spool"), spool.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { sp.Close() })
	tb, _ := profile.Build("thingsboard-gateway", profile.Settings{"PROTOCOL": "modbus"})
	return &Bridge{Profiles: []profile.Profile{tb}, Spool: sp, Sender: api,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)), DeadLetterDir: dir}, dir
}

func tel(device string, ts int64, v float64) []byte {
	b, _ := json.Marshal(map[string]any{device: []any{map[string]any{"ts": ts, "values": map[string]any{"t": v}}}})
	return b
}

func drain(t *testing.T, b *Bridge) {
	t.Helper()
	for i := 0; i < 100; i++ {
		n, err := b.UploadOnce(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		if n == 0 {
			return
		}
	}
	t.Fatal("spool did not drain")
}

func TestOfflineThenOnlineDeliversEachReadingOnce(t *testing.T) {
	api := &fakeAPI{down: true}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	base := now.Add(-time.Hour).UnixMilli()
	for i := 0; i < 1200; i++ {
		if err := b.Handle("v1/gateway/telemetry", tel("plc", base+int64(i)*1000, float64(i)), now, false); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := b.UploadOnce(context.Background()); err == nil {
		t.Fatal("upload should fail while the API is down")
	}
	if got, _ := b.Spool.Peek(2000); len(got) != 1200 {
		t.Fatalf("spool holds %d, want 1200", len(got))
	}
	api.down = false
	drain(t, b)
	if api.count() != 1200 {
		t.Fatalf("stored %d, want 1200", api.count())
	}
	if api.batches < 4 { // 1 failed + 3 batches of at most 500
		t.Fatalf("batches %d", api.batches)
	}
}

func TestReplayAfterCrashIsDuplicateNotNewRow(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	msg := tel("plc", now.Add(-time.Minute).UnixMilli(), 1)
	_ = b.Handle("v1/gateway/telemetry", msg, now, false)
	drain(t, b)
	// The broker sends it again (bridge crashed before the PUBACK): same id.
	_ = b.Handle("v1/gateway/telemetry", msg, now.Add(5*time.Second), false)
	drain(t, b)
	if api.count() != 1 {
		t.Fatalf("stored %d rows, want 1", api.count())
	}
}

func TestRedeliveryWithoutSourceTimeIsDropped(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	payload := []byte(`{"plc": [{"t": 5}, {"h": 6}]}`) // no ts: the bridge's own time
	_ = b.Handle("v1/gateway/telemetry", payload, now, false)
	_ = b.Handle("v1/gateway/telemetry", payload, now.Add(3*time.Second), true) // MQTT DUP flag
	drain(t, b)
	if api.count() != 2 { // both readings of the first message, none of the repeat
		t.Fatalf("stored %d, want 2", api.count())
	}
}

func TestSameValueSentAgainIsANewReading(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	payload := []byte(`{"plc": [{"t": 5}]}`)
	for i := 0; i < 3; i++ { // a sensor that reports an unchanged value every 15 s
		_ = b.Handle("v1/gateway/telemetry", payload, now.Add(time.Duration(i)*15*time.Second), false)
	}
	drain(t, b)
	if api.count() != 3 {
		t.Fatalf("stored %d, want 3", api.count())
	}
}

func TestRedeliveryAfterFailedSpoolWriteIsKept(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	payload := []byte(`{"plc": [{"t": 5}]}`)
	b.Spool.Close() // every write fails, like a full disk
	if err := b.Handle("v1/gateway/telemetry", payload, now, false); err == nil {
		t.Fatal("a failed spool write must not be acknowledged")
	}
	if b.recent.has(recentKey("v1/gateway/telemetry", payload, 0), now) {
		t.Fatal("a message that was not kept must not count as seen")
	}
}

func TestFailedFreshDeliveryIsKeptAfterAnEarlierSameReading(t *testing.T) {
	api := &fakeAPI{}
	b, dir := newBridge(t, api)
	now := time.Now().UTC()
	topic, payload := "v1/gateway/telemetry", []byte(`{"plc": [{"t": 5}]}`)
	if err := b.Delivery(topic, payload, now, false, 7); err != nil {
		t.Fatal(err)
	}
	// A new reading with the same value; its write fails (full disk) ...
	b.Spool.Close()
	if err := b.Delivery(topic, payload, now.Add(10*time.Second), false, 8); err == nil {
		t.Fatal("failed write acknowledged")
	}
	sp, err := spool.Open(filepath.Join(dir, "spool"), spool.Options{})
	if err != nil {
		t.Fatal(err)
	}
	b.Spool = sp
	t.Cleanup(func() { sp.Close() })
	// ... and the broker sends it again with DUP: it must be kept now.
	if err := b.Delivery(topic, payload, now.Add(11*time.Second), true, 8); err != nil {
		t.Fatal(err)
	}
	drain(t, b)
	if api.count() != 2 {
		t.Fatalf("stored %d, want 2", api.count())
	}
}

func TestRedeliveryOfAnotherPublicationIsKept(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	topic, payload := "v1/gateway/telemetry", []byte(`{"plc": [{"t": 5}]}`)
	_ = b.Delivery(topic, payload, now, false, 1)
	// A second publication with the same value, delivered but lost before the bridge read it.
	_ = b.Delivery(topic, payload, now.Add(time.Second), true, 2)
	// And a real redelivery of the first one.
	_ = b.Delivery(topic, payload, now.Add(2*time.Second), true, 1)
	drain(t, b)
	if api.count() != 2 {
		t.Fatalf("stored %d, want 2", api.count())
	}
}

func TestSameThingOnTwoGatewaysGetsTwoIDs(t *testing.T) {
	now := time.Now().UTC()
	payload := tel("Pump 1", now.UnixMilli(), 1)
	ids := map[string]bool{}
	for _, dev := range []string{"device-a", "device-b"} {
		api := &fakeAPI{}
		b, _ := newBridge(t, api)
		b.DeviceID = dev
		_ = b.Handle("v1/gateway/telemetry", payload, now, false)
		drain(t, b)
		for id := range api.stored {
			ids[id] = true
			if len(id) > 64 {
				t.Fatalf("id %q is longer than the data API allows", id)
			}
		}
	}
	if len(ids) != 2 {
		t.Fatalf("ids %v, want one per gateway", ids)
	}
}

func TestBrokenAndRejectedAreDeadLettered(t *testing.T) {
	api := &fakeAPI{reject: `"t":13`}
	b, dir := newBridge(t, api)
	now := time.Now().UTC()
	_ = b.Handle("v1/gateway/telemetry", []byte("{broken"), now, false)
	_ = b.Handle("v1/gateway/telemetry", tel("plc", now.UnixMilli(), 13), now, false)
	_ = b.Handle("v1/gateway/telemetry", tel("plc", now.UnixMilli()+1, 14), now, false)
	drain(t, b)
	s := b.Snapshot()
	if s.Broken != 1 || s.Rejected != 1 || s.Uploaded != 1 {
		t.Fatalf("status %+v", s)
	}
	dl, _ := os.ReadFile(filepath.Join(dir, "dead-letter.jsonl"))
	if strings.Count(string(dl), "\n") != 2 {
		t.Fatalf("dead letters:\n%s", dl)
	}
}

func TestBatchRefusedAsWholeIsSentOneByOne(t *testing.T) {
	api := &fakeAPI{tooBig: true}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	for i := 0; i < 3; i++ {
		_ = b.Handle("v1/gateway/telemetry", tel("plc", now.UnixMilli()+int64(i), float64(i)), now, false)
	}
	drain(t, b)
	if api.count() != 3 {
		t.Fatalf("stored %d", api.count())
	}
}

func TestTooOldIsExpiredNotRetried(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	_ = b.Handle("v1/gateway/telemetry", tel("plc", now.Add(-40*24*time.Hour).UnixMilli(), 1), now, false)
	drain(t, b)
	if api.count() != 0 || b.Snapshot().Expired != 1 {
		t.Fatalf("stored %d, status %+v", api.count(), b.Snapshot())
	}
}

func TestUnknownTopicIgnored(t *testing.T) {
	b, _ := newBridge(t, &fakeAPI{})
	if err := b.Handle("other/topic", []byte(`{}`), time.Now(), false); err != nil {
		t.Fatal(err)
	}
	if b.Snapshot().Ignored != 1 {
		t.Fatal("not counted as ignored")
	}
}

func TestStatusMessageShape(t *testing.T) {
	b, _ := newBridge(t, &fakeAPI{})
	var m map[string]any
	if err := json.Unmarshal(b.StatusMessage(true), &m); err != nil {
		t.Fatal(err)
	}
	// No id: the data API gives each one its own, so every gateway's status is stored.
	if m["stream"] != "bridge.status" || m["kind"] != "telemetry" || m["id"] != nil {
		t.Fatalf("%v", m)
	}
}

func TestFreshDataAfterExpiredIsSent(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	_ = b.Handle("v1/gateway/telemetry", tel("plc", now.Add(-40*24*time.Hour).UnixMilli(), 1), now, false)
	drain(t, b)
	_ = b.Handle("v1/gateway/telemetry", tel("plc", now.UnixMilli(), 2), now, false)
	_ = b.Handle("v1/gateway/connect", []byte(`{"device":"plc"}`), now, false)
	drain(t, b)
	if api.count() != 2 {
		t.Fatalf("stored %d, status %+v", api.count(), b.Snapshot())
	}
}

func TestGatewaySessionLimitsAreAnswered(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	var sent []string
	b.Publish = func(topic string, payload []byte) { sent = append(sent, topic+" "+string(payload)) }
	_ = b.Handle("v1/devices/me/rpc/request/7", []byte(`{"method":"getSessionLimits","params":{"timeout":5000}}`), time.Now(), false)
	_ = b.Handle("v1/devices/me/rpc/request/8", []byte(`{"method":"somethingElse"}`), time.Now(), false)
	if len(sent) != 1 || !strings.HasPrefix(sent[0], "v1/devices/me/rpc/response/7 {\"rateLimits\"") {
		t.Fatalf("sent %q", sent)
	}
	drain(t, b)
	if api.count() != 0 {
		t.Fatal("the RPC itself is no data")
	}
}

func TestOnlyUnacknowledgedDeliveriesCountAsRedeliveries(t *testing.T) {
	api := &fakeAPI{}
	b, _ := newBridge(t, api)
	now := time.Now().UTC()
	topic, payload := "v1/gateway/telemetry", []byte(`{"plc": [{"t": 5}]}`)
	_ = b.Delivery(topic, payload, now, false, 7) // kept and acknowledged long before the drop
	b.SessionEnded(now.Add(30*time.Second), time.Second)
	// The broker reused packet id 7 for a new reading with the same value, resent after the reconnect.
	_ = b.Delivery(topic, payload, now.Add(31*time.Second), true, 7)
	drain(t, b)
	if api.count() != 2 {
		t.Fatalf("stored %d, want 2", api.count())
	}
}

func TestZigbeeReadingsBeforeTheDeviceListSurviveAFailedWrite(t *testing.T) {
	api := &fakeAPI{}
	b, dir := newBridge(t, api)
	p, err := profile.Build("zigbee2mqtt", profile.Settings{})
	if err != nil {
		t.Fatal(err)
	}
	b.Profiles = []profile.Profile{p}
	if got := b.StateTopics(); len(got) != 1 || got[0] != "zigbee2mqtt/bridge/devices" {
		t.Fatalf("state topics %v", got)
	}
	now := time.Now().UTC()
	list := []byte(`[{"ieee_address": "0x01", "friendly_name": "kitchen"}]`)
	if err := b.Handle("zigbee2mqtt/kitchen", []byte(`{"temperature": 21}`), now, false); err != nil {
		t.Fatal(err)
	}
	b.Spool.Close() // every write fails, like a full disk
	if err := b.Handle("zigbee2mqtt/bridge/devices", list, now, false); err == nil {
		t.Fatal("the list was acknowledged, the reading was not written")
	}
	sp, err := spool.Open(filepath.Join(dir, "spool"), spool.Options{})
	if err != nil {
		t.Fatal(err)
	}
	b.Spool = sp
	t.Cleanup(func() { sp.Close() })
	for range 2 { // the list again after the reconnect, and once more
		if err := b.Handle("zigbee2mqtt/bridge/devices", list, now, true); err != nil {
			t.Fatal(err)
		}
	}
	drain(t, b)
	if n := b.Snapshot().Spooled; n != 1 || api.count() != 1 {
		t.Fatalf("spooled %d, stored %d, want 1", n, api.count())
	}
	for _, raw := range api.stored {
		if !strings.Contains(string(raw), `"things.zigbee.0x01"`) {
			t.Fatalf("stored %s", raw)
		}
	}
}
