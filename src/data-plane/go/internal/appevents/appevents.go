// Package appevents puts application events from devices on JetStream, so the
// rule processor can evaluate them (issue #139).
//
// The data API stores an event first, then publishes it on app.v1.<org>.<device>.
// When NATS does not acknowledge, the event goes to a PostgreSQL outbox before the
// sender is answered, and a relay publishes it later: a NATS outage loses nothing
// and leaves nothing unevaluated. Only newly stored events are forwarded, so the
// rule engine never sees data that storage dropped as a duplicate. A failure here
// never fails the write: the event is stored either way. clickhouse-writer does
// not read these subjects: the events are already stored.
package appevents

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"meteorcloud/dataplane/internal/envelope"
	"meteorcloud/dataplane/internal/storage"
)

// SubjectPrefix is the subject family; the stream captures SubjectPrefix + ".>".
const SubjectPrefix = "app.v1"

// MsgIDPrefix keeps app event message ids apart from device events in the
// stream's duplicate window.
const MsgIDPrefix = "app:"

// Subject is where ev goes: app.v1.<org>.<device>.
func Subject(ev *envelope.Event) string {
	return SubjectPrefix + "." + ev.OrganizationID + "." + ev.DeviceID
}

// Eligible reports whether ev is an application event from a device. Cloud
// instances (no device) are out of scope for the rule engine; platform streams
// (meteor.*) reach JetStream through device-ingest already.
func Eligible(ev *envelope.Event) bool {
	if ev.DeviceID == "" || ev.ApplicationID == "" || ev.OrganizationID == "" {
		return false
	}
	if ev.Stream == "meteor" || strings.HasPrefix(ev.Stream, "meteor.") {
		return false
	}
	// Subject tokens: ids are UUIDs, but never let one split or widen a subject.
	return token(ev.OrganizationID) && token(ev.DeviceID)
}

func token(s string) bool {
	return s != "" && !strings.ContainsAny(s, ".*> \t\r\n")
}

// Permanent reports whether a publish can never succeed, however often it is
// retried: the message is too large, or the server refused it (wrong stream,
// over the stream's message size). Outages, timeouts and 5xx are not permanent.
func Permanent(err error) bool {
	if errors.Is(err, nats.ErrMaxPayload) {
		return true
	}
	// 4xx: the request itself is wrong. 5xx (JetStream temporarily unavailable,
	// no leader) heals.
	var api *jetstream.APIError
	return errors.As(err, &api) && api.Code >= 400 && api.Code < 500
}

// Publisher stores an event on a subject and waits for the acknowledgement
// (natsjs.Publisher).
type Publisher interface {
	Publish(ctx context.Context, subject string, ev *envelope.Event) (duplicate bool, err error)
}

// Outbox keeps events NATS did not take (storage.Postgres).
type Outbox interface {
	AddOutbox(ctx context.Context, entries []storage.OutboxEntry) error
	RelayOutbox(ctx context.Context, limit int, publish func(context.Context, storage.OutboxEntry) error) (int, error)
	OutboxDepth(ctx context.Context) (int64, error)
}

// Observer records what happened (Prometheus in the data API).
type Observer interface {
	AppEventsForwarded(result string, n int)
	AppEventsOutbox(depth int64)
}

// Forwarder publishes eligible events, falling back to the outbox.
type Forwarder struct {
	Publisher Publisher
	Outbox    Outbox // nil: no fallback, an event NATS does not take is not evaluated
	Observer  Observer
	Log       *slog.Logger
	// Connected, when set, reports whether NATS is reachable now. While it is not,
	// events go straight to the outbox instead of waiting Timeout for each batch.
	Connected   func() bool
	Concurrency int           // parallel publishes per batch (default 32)
	Timeout     time.Duration // per batch before falling back (default 3s)
	// MaxOutbox bounds the outbox (0: no limit). Past it, new events are dropped
	// for the rule engine (still stored) and counted as "dropped".
	MaxOutbox int64
	// Cooldown: after a batch fails, later batches go straight to the outbox for
	// this long, so a JetStream that accepts connections but does not acknowledge
	// costs one Timeout, not one per batch (default 10s). The relay closes it early.
	Cooldown time.Duration

	depth     atomic.Int64 // outbox entries, as last counted plus those added since
	openUntil atomic.Int64 // unix nanos; publishing is skipped before this
}

// Forward publishes the eligible events in events (newly stored ones). It returns
// an error when some event is neither on JetStream nor in the outbox: it is
// stored, but the rule engine will not see it.
func (f *Forwarder) Forward(ctx context.Context, events []*envelope.Event) error {
	var todo []*envelope.Event
	for _, ev := range events {
		if Eligible(ev) {
			todo = append(todo, ev)
		}
	}
	if len(todo) == 0 {
		return nil
	}
	conc, timeout := f.Concurrency, f.Timeout
	if conc <= 0 {
		conc = 32
	}
	if timeout <= 0 {
		timeout = 3 * time.Second
	}
	skip := f.Outbox != nil && ((f.Connected != nil && !f.Connected()) || time.Now().UnixNano() < f.openUntil.Load())
	pctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	const (
		ok = iota
		retry
		never
	)
	result := make([]int, len(todo))
	var dup atomic.Int64
	var wg sync.WaitGroup
	sem := make(chan struct{}, conc)
	for i, ev := range todo {
		if skip {
			result[i] = retry
			continue
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(i int, ev *envelope.Event) {
			defer wg.Done()
			defer func() { <-sem }()
			d, err := f.Publisher.Publish(pctx, Subject(ev), ev)
			switch {
			case err == nil:
				if d {
					dup.Add(1)
				}
			case Permanent(err):
				result[i] = never
				f.warn("app event refused by NATS; stored but not evaluated by rules", ev, err)
			default:
				result[i] = retry
			}
		}(i, ev)
	}
	wg.Wait()
	var later []storage.OutboxEntry
	refused := 0
	for i, ev := range todo {
		switch result[i] {
		case retry:
			later = append(later, storage.OutboxEntry{Subject: Subject(ev), Event: ev})
		case never:
			refused++
		}
	}
	published := len(todo) - len(later) - refused
	f.observe("published", published-int(dup.Load()))
	f.observe("duplicate", int(dup.Load()))
	f.observe("refused", refused)
	if len(later) == 0 {
		return nil
	}
	if !skip && f.Outbox != nil {
		cd := f.Cooldown
		if cd <= 0 {
			cd = 10 * time.Second
		}
		f.openUntil.Store(time.Now().Add(cd).UnixNano())
	}
	if f.Outbox == nil {
		f.observe("failed", len(later))
		return fmt.Errorf("%d app events not published to JetStream", len(later))
	}
	if f.MaxOutbox > 0 && f.depth.Load()+int64(len(later)) > f.MaxOutbox {
		f.observe("dropped", len(later))
		return fmt.Errorf("app event outbox full (%d): %d events not kept for the rule engine", f.MaxOutbox, len(later))
	}
	if err := f.Outbox.AddOutbox(ctx, later); err != nil {
		f.observe("failed", len(later))
		return fmt.Errorf("%d app events neither published nor kept in the outbox: %w", len(later), err)
	}
	f.depth.Add(int64(len(later)))
	f.observe("outbox", len(later))
	return nil
}

func (f *Forwarder) observe(result string, n int) {
	if f.Observer != nil && n > 0 {
		f.Observer.AppEventsForwarded(result, n)
	}
}

func (f *Forwarder) warn(msg string, ev *envelope.Event, err error) {
	if f.Log != nil {
		f.Log.Warn(msg, "organization_id", ev.OrganizationID, "device_id", ev.DeviceID, "event_id", ev.ID, "error", err.Error())
	}
}

// Relay publishes outbox entries every interval until ctx ends.
func (f *Forwarder) Relay(ctx context.Context, every time.Duration) {
	if f.Outbox == nil {
		return
	}
	for {
		f.relayOnce(ctx)
		select {
		case <-ctx.Done():
			return
		case <-time.After(every):
		}
	}
}

func (f *Forwarder) relayOnce(ctx context.Context) {
	const batch = 500
	for {
		refused := 0
		n, err := f.Outbox.RelayOutbox(ctx, batch, func(c context.Context, e storage.OutboxEntry) error {
			pctx, cancel := context.WithTimeout(c, 5*time.Second)
			defer cancel()
			_, err := f.Publisher.Publish(pctx, e.Subject, e.Event)
			if err != nil && Permanent(err) {
				// Never publishable: drop it rather than block every entry behind it.
				refused++
				f.warn("app event in the outbox refused by NATS; dropped", e.Event, err)
				return nil
			}
			return err
		})
		f.observe("relayed", n-refused)
		f.observe("refused", refused)
		if n > refused {
			f.openUntil.Store(0) // NATS takes events again
		}
		if err != nil {
			if !errors.Is(err, context.Canceled) && f.Log != nil {
				f.Log.Warn("app event outbox: publish failed, retrying later", "published", n, "error", err.Error())
			}
			break
		}
		if n < batch {
			break
		}
	}
	if d, err := f.Outbox.OutboxDepth(ctx); err == nil {
		f.depth.Store(d)
		if f.Observer != nil {
			f.Observer.AppEventsOutbox(d)
		}
	}
}
