// Package bridge ties it together: local broker -> profiles -> spool -> data API.
package bridge

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"time"

	"meteorcloud/bridge/internal/profile"
	"meteorcloud/bridge/internal/spool"
	"meteorcloud/bridge/internal/thing"
	"meteorcloud/bridge/internal/uplink"
)

// Sender is the data API client (uplink.Client in production).
type Sender interface {
	Send(ctx context.Context, messages []json.RawMessage) ([]uplink.Result, error)
}

// MaxAge is the oldest message the data API accepts (30 days); older spooled
// messages are dropped and counted instead of being refused forever.
const MaxAge = 30*24*time.Hour - time.Hour

// Bridge maps local messages, spools them and uploads them.
type Bridge struct {
	Profiles []profile.Profile
	Spool    *spool.Spool
	Sender   Sender
	Log      *slog.Logger
	// DeadLetterDir keeps messages that can never be sent (broken payloads, refusals).
	DeadLetterDir string
	// Publish sends a profile's answer on the local broker (nil: answers are dropped).
	Publish func(topic string, payload []byte)
	// DeviceID (METEORCLOUD_DEVICE_ID) goes into every id, because ids are unique
	// per organization and two gateways can have a thing of the same name.
	DeviceID string
	// Now is the clock (tests).
	Now func() time.Time

	recent recentFilter

	received, mapped, ignored, broken, rejected, expired, uploaded atomic.Uint64
	things                                                         sync.Map
	lastUpload                                                     atomic.Int64
	lastError                                                      atomic.Value
}

func (b *Bridge) now() time.Time {
	if b.Now != nil {
		return b.Now()
	}
	return time.Now().UTC()
}

// Filters lists the topics of every profile.
func (b *Bridge) Filters() []string {
	var out []string
	seen := map[string]bool{}
	for _, p := range b.Profiles {
		for _, f := range p.Filters() {
			if !seen[f] {
				seen[f] = true
				out = append(out, f)
			}
		}
	}
	return out
}

// StateTopics lists the topics whose retained messages the profiles need at every connect.
func (b *Bridge) StateTopics() []string {
	var out []string
	for _, p := range b.Profiles {
		if s, ok := p.(profile.Stater); ok {
			out = append(out, s.StateTopics()...)
		}
	}
	return out
}

// Handle is Delivery without a packet id (tests, callers that have none).
func (b *Bridge) Handle(topic string, payload []byte, received time.Time, dup bool) error {
	return b.Delivery(topic, payload, received, dup, 0)
}

// Delivery is the local broker handler: map, then spool. It returns an error
// only when the spool could not be written, so the message is not acknowledged.
// dup is the MQTT DUP flag (the broker may have sent this message before) and
// packetID its MQTT packet id, which a redelivery keeps.
func (b *Bridge) Delivery(topic string, payload []byte, received time.Time, dup bool, packetID uint16) error {
	b.received.Add(1)
	var msgs []thing.Message
	handled := false
	for _, p := range b.Profiles {
		if !matchesAny(p.Filters(), topic) {
			continue
		}
		handled = true
		if r, ok := p.(profile.Replier); ok && b.Publish != nil {
			for _, reply := range r.Replies(profile.Input{Topic: topic, Payload: payload, Received: received}) {
				b.Publish(reply.Topic, reply.Payload)
			}
		}
		out, err := p.Map(profile.Input{Topic: topic, Payload: payload, Received: received})
		var partial *profile.PartialError
		switch {
		case errors.As(err, &partial):
			// Some readings were bad: keep the rest, report the bad ones.
			b.broken.Add(uint64(len(partial.Problems)))
			b.deadLetter("broken", p.Name(), topic, payload, partial.Error())
			msgs = append(msgs, out...)
		case errors.Is(err, profile.ErrIgnored):
			b.ignored.Add(1)
		case err != nil:
			b.broken.Add(1)
			b.deadLetter("broken", p.Name(), topic, payload, err.Error())
		default:
			msgs = append(msgs, out...)
		}
	}
	if !handled {
		b.ignored.Add(1)
		return nil
	}
	// A message without its own time gets the time it arrived, so an MQTT
	// redelivery of it would get a new id. A redelivery has the DUP flag and the
	// same packet id: drop it when this process already kept that delivery. A
	// sensor that sends the same value again sends a new message (no DUP flag,
	// another packet id), which is kept.
	timeless := false
	for i := range msgs {
		if !msgs[i].SourceTime {
			timeless = true
			break
		}
	}
	key := recentKey(topic, payload, packetID)
	redelivery := timeless && dup && b.recent.has(key, received)
	records := make([][]byte, 0, len(msgs))
	for i := range msgs {
		m := &msgs[i]
		if !m.SourceTime && redelivery {
			continue
		}
		if err := m.Validate(); err != nil {
			b.broken.Add(1)
			b.deadLetter("invalid", m.Data.Thing.Source, topic, payload, err.Error())
			continue
		}
		if b.DeviceID != "" {
			m.ID = thing.ForDevice(b.DeviceID, m.ID)
		}
		raw, err := json.Marshal(m)
		if err != nil {
			continue
		}
		records = append(records, raw)
		b.things.Store(m.Data.Thing.Key, struct{}{})
	}
	if err := b.Spool.Append(records...); err != nil {
		if timeless && !redelivery {
			// Not kept: the redelivery must not be taken for an earlier, kept one.
			b.recent.forget(key)
		}
		return fmt.Errorf("spool: %w", err)
	}
	for _, p := range b.Profiles {
		if k, ok := p.(profile.Keeper); ok && matchesAny(p.Filters(), topic) {
			k.Kept()
		}
	}
	if timeless {
		// Only once it is on disk: a failed write is redelivered and must be kept then.
		b.recent.add(key, received)
	}
	b.mapped.Add(uint64(len(records)))
	return nil
}

// SessionEnded is called when the local broker connection ends. Only messages
// kept within window before that can still be unacknowledged and come again
// (with DUP); every other entry is forgotten, because the broker may give its
// packet id to a new message.
func (b *Bridge) SessionEnded(at time.Time, window time.Duration) {
	b.recent.keepSince(at.Add(-window))
}

// Run uploads spooled messages until ctx ends.
func (b *Bridge) Run(ctx context.Context) {
	delay := time.Second
	for ctx.Err() == nil {
		sent, err := b.UploadOnce(ctx)
		if err != nil {
			b.lastError.Store(err.Error())
			var re *uplink.RetryError
			wait := delay
			if errors.As(err, &re) && re.After > wait {
				wait = re.After
			}
			b.Log.Warn("upload failed, keeping data on disk", "err", err, "retry_in", wait)
			select {
			case <-ctx.Done():
				return
			case <-time.After(wait):
			}
			delay = min(delay*2, 5*time.Minute)
			continue
		}
		delay = time.Second
		if sent > 0 {
			continue // more may be waiting
		}
		select {
		case <-ctx.Done():
			return
		case <-b.Spool.Notify():
		case <-time.After(5 * time.Second):
		}
	}
}

// UploadOnce sends one batch and returns how many messages it settled.
func (b *Bridge) UploadOnce(ctx context.Context) (int, error) {
	recs, err := b.Spool.Peek(uplink.MaxBatch)
	if err != nil || len(recs) == 0 {
		return 0, err
	}
	now := b.now()
	batch := make([]json.RawMessage, 0, len(recs))
	idx := make([]int, 0, len(recs)) // record index of each batch entry
	var expired []int                // record indexes, counted once they are committed
	for i, r := range recs {
		var head struct {
			Time time.Time `json:"time"`
		}
		if json.Unmarshal(r.Data, &head) == nil && now.Sub(head.Time) > MaxAge {
			expired = append(expired, i)
			continue
		}
		batch = append(batch, r.Data)
		idx = append(idx, i)
	}
	last := recs[len(recs)-1].Next
	if len(batch) == 0 {
		return len(recs), b.commit(last, len(expired))
	}
	results, err := b.Sender.Send(ctx, batch)
	var be *uplink.BatchError
	if errors.As(err, &be) {
		// The batch as a whole is refused (too large, forbidden): send one by one
		// so one bad message cannot hold back the rest.
		return b.oneByOne(ctx, recs, batch, idx, expired, last)
	}
	if err != nil {
		return 0, err
	}
	for i, res := range results {
		if res.Status == uplink.Rejected {
			b.rejected.Add(1)
			reason := ""
			if res.Error != nil {
				reason = res.Error.Code + ": " + res.Error.Message
			}
			b.deadLetter("rejected", "", "", batch[i], reason)
		} else {
			b.uploaded.Add(1)
		}
	}
	b.lastUpload.Store(b.now().UnixNano())
	return len(recs), b.commit(last, len(expired))
}

// commit settles everything before pos and counts the expired records it settles.
func (b *Bridge) commit(pos spool.Position, expired int) error {
	if err := b.Spool.Commit(pos); err != nil {
		return err
	}
	b.expired.Add(uint64(expired))
	return nil
}

func (b *Bridge) oneByOne(ctx context.Context, recs []spool.Record, batch []json.RawMessage, idx, expired []int, last spool.Position) (int, error) {
	for i, raw := range batch {
		res, err := b.Sender.Send(ctx, []json.RawMessage{raw})
		var be *uplink.BatchError
		switch {
		case errors.As(err, &be):
			b.rejected.Add(1)
			b.deadLetter("rejected", "", "", raw, be.Error())
		case err != nil:
			// Keep what is settled so far; the rest is retried.
			if i > 0 {
				n := 0
				for _, e := range expired {
					if e < idx[i-1] {
						n++
					}
				}
				_ = b.commit(recs[idx[i-1]].Next, n)
			}
			return i, err
		case res[0].Status == uplink.Rejected:
			b.rejected.Add(1)
			b.deadLetter("rejected", "", "", raw, res[0].Status)
		default:
			b.uploaded.Add(1)
			b.lastUpload.Store(b.now().UnixNano())
		}
	}
	return len(recs), b.commit(last, len(expired))
}

// deadLetter appends what can never be sent to a capped file, for diagnosis.
func (b *Bridge) deadLetter(why, source, topic string, payload []byte, reason string) {
	b.Log.Warn("message not forwarded", "why", why, "source", source, "topic", topic, "reason", reason, "bytes", len(payload))
	if b.DeadLetterDir == "" {
		return
	}
	path := filepath.Join(b.DeadLetterDir, "dead-letter.jsonl")
	if info, err := os.Stat(path); err == nil && info.Size() > 16<<20 {
		_ = os.Rename(path, path+".1")
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	if len(payload) > 4096 {
		payload = payload[:4096]
	}
	line, _ := json.Marshal(map[string]any{"at": b.now(), "why": why, "source": source, "topic": topic, "reason": reason, "payload": string(payload)})
	_, _ = f.Write(append(line, '\n'))
}

// Status is what the bridge reports on bridge.status and /healthz.
type Status struct {
	Received      uint64    `json:"received"`
	Spooled       uint64    `json:"spooled"`
	Ignored       uint64    `json:"ignored"`
	Broken        uint64    `json:"broken"`
	Rejected      uint64    `json:"rejected"`
	Expired       uint64    `json:"expired"`
	Uploaded      uint64    `json:"uploaded"`
	Dropped       uint64    `json:"dropped_full_spool"`
	Unreadable    uint64    `json:"unreadable_segments,omitempty"`
	SpoolBytes    int64     `json:"spool_bytes"`
	Things        int       `json:"things"`
	LastUpload    time.Time `json:"last_upload,omitzero"`
	LastError     string    `json:"last_error,omitempty"`
	LocalBrokerUp bool      `json:"local_broker_up"`
}

// Snapshot returns the counters.
func (b *Bridge) Snapshot() Status {
	st := b.Spool.Stats()
	n := 0
	b.things.Range(func(any, any) bool { n++; return true })
	s := Status{
		Received: b.received.Load(), Spooled: b.mapped.Load(), Ignored: b.ignored.Load(), Broken: b.broken.Load(),
		Rejected: b.rejected.Load(), Expired: b.expired.Load(), Uploaded: b.uploaded.Load(),
		Dropped: st.Dropped, Unreadable: st.Unreadable, SpoolBytes: st.Bytes, Things: n,
	}
	if t := b.lastUpload.Load(); t > 0 {
		s.LastUpload = time.Unix(0, t).UTC()
	}
	if e, ok := b.lastError.Load().(string); ok {
		s.LastError = e
	}
	return s
}

// StatusMessage is the bridge's own telemetry (stream bridge.status), sent directly, never spooled.
func (b *Bridge) StatusMessage(localUp bool) json.RawMessage {
	s := b.Snapshot()
	s.LocalBrokerUp = localUp
	now := b.now()
	raw, _ := json.Marshal(map[string]any{
		"kind":   "telemetry",
		"stream": "bridge.status",
		"time":   now,
		"data":   s,
	})
	return raw
}

func matchesAny(filters []string, topic string) bool {
	for _, f := range filters {
		if profile.Match(f, topic) {
			return true
		}
	}
	return false
}

// recentFilter remembers (topic, payload) of kept messages without their own
// time for two minutes, so an MQTT redelivery does not become a second reading.
type recentFilter struct {
	mu    sync.Mutex
	times map[[32]byte]time.Time
}

func recentKey(topic string, payload []byte, packetID uint16) [32]byte {
	h := sha256.New()
	h.Write([]byte{byte(packetID >> 8), byte(packetID)})
	h.Write([]byte(topic))
	h.Write([]byte{0})
	h.Write(payload)
	var key [32]byte
	copy(key[:], h.Sum(nil))
	return key
}

func (r *recentFilter) has(key [32]byte, now time.Time) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	t, ok := r.times[key]
	return ok && now.Sub(t) < 2*time.Minute
}

func (r *recentFilter) keepSince(t time.Time) {
	r.mu.Lock()
	defer r.mu.Unlock()
	for k, at := range r.times {
		if at.Before(t) {
			delete(r.times, k)
		}
	}
}

func (r *recentFilter) forget(key [32]byte) {
	r.mu.Lock()
	defer r.mu.Unlock()
	delete(r.times, key)
}

func (r *recentFilter) add(key [32]byte, now time.Time) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.times == nil {
		r.times = map[[32]byte]time.Time{}
	}
	if len(r.times) > 50_000 {
		for k, t := range r.times {
			if now.Sub(t) > 2*time.Minute {
				delete(r.times, k)
			}
		}
	}
	r.times[key] = now
}
