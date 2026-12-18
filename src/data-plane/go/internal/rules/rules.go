// Package rules is the entry point of the rule engine for the rest of the data plane.
//
// It is the only rules package that knows the data plane's event envelope: Processor
// turns an envelope.Event into the engine's own eval.Event and hands it to the
// engine. A different event source (another queue, an HTTP feed, a replay tool)
// only needs its own small conversion function; the engine does not change.
//
// Layout:
//
//	dsl     versioned JSON rule definition and validation
//	eval    compiled condition tree, stateful nodes, pure evaluation
//	state   durable records and the Store (memory, PostgreSQL schema "rules")
//	engine  candidate selection, dedup, ordering, alert state machine, timers, outbox
package rules

import (
	"context"
	"fmt"
	"sync"
	"time"

	"meteorcloud/dataplane/internal/envelope"
	"meteorcloud/dataplane/internal/rules/engine"
	"meteorcloud/dataplane/internal/rules/eval"
)

// FromEnvelope converts a normalized data-plane event. Organization and device come
// from the envelope, which takes them from the authenticated connection; the payload
// is only ever read as metric fields.
func FromEnvelope(ev *envelope.Event) (*eval.Event, error) {
	if ev == nil {
		return nil, fmt.Errorf("%w: nil event", engine.ErrPermanent)
	}
	fields, err := eval.FlattenJSON(ev.Data)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", engine.ErrPermanent, err)
	}
	return &eval.Event{ID: ev.ID, OrgID: ev.OrganizationID, DeviceID: ev.DeviceID, ApplicationID: ev.ApplicationID, Kind: ev.Kind,
		Stream: ev.Stream, Time: ev.Time.UTC(), Fields: fields}, nil
}

// Processor feeds envelope events to the engine. Its Handle method matches the rule
// processor consumer's handler: nil acknowledges the event, an error asks for a
// redelivery, and an error wrapping engine.ErrPermanent must terminate the event.
type Processor struct {
	Engine *engine.Engine
	// AppLimit bounds how many live application events per second one organization
	// may put through the engine (nil: no limit). Events over it are acknowledged
	// without evaluation and counted as dropped ("rate_limited"), so one noisy
	// organization cannot hold back every other one's rules. A backlog (events the
	// data API received more than liveFor ago, after a rule processor outage) is not
	// limited: it is catching up, not new load.
	AppLimit *OrgLimiter
}

const liveFor = time.Minute

// Handle converts and evaluates one event.
func (p *Processor) Handle(ctx context.Context, ev *envelope.Event) error {
	if ev != nil && ev.DeviceID == "" {
		return nil // events without a device (cloud instances) are not evaluated
	}
	if ev != nil && ev.ApplicationID != "" {
		// Cheap checks before decoding: most app streams have no rule.
		if !p.Engine.WantsStream(ev.OrganizationID, ev.Stream) {
			return nil
		}
		if !p.Engine.Ready() {
			return engine.ErrNotReady // redelivered; no token spent
		}
		live := ev.ReceivedAt.IsZero() || time.Since(ev.ReceivedAt) < liveFor
		if p.AppLimit != nil && live && !p.AppLimit.Allow(ev.OrganizationID) {
			p.Engine.Drop("rate_limited")
			return nil
		}
	}
	e, err := FromEnvelope(ev)
	if err != nil {
		return err
	}
	return p.Engine.Handle(ctx, e)
}

// OrgLimiter is a token bucket per organization. Safe for concurrent use.
type OrgLimiter struct {
	rate, burst float64
	now         func() time.Time
	mu          sync.Mutex
	buckets     map[string]*orgBucket
}

type orgBucket struct {
	tokens float64
	at     time.Time
}

// NewOrgLimiter allows perSecond events per organization with bursts of burst
// (at least 1). perSecond <= 0 returns nil: no limit.
func NewOrgLimiter(perSecond float64, burst int) *OrgLimiter {
	if perSecond <= 0 {
		return nil
	}
	return &OrgLimiter{rate: perSecond, burst: max(float64(burst), 1), now: time.Now, buckets: map[string]*orgBucket{}}
}

// Allow takes one token from the organization's bucket.
func (l *OrgLimiter) Allow(orgID string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	now := l.now()
	b, ok := l.buckets[orgID]
	if !ok {
		if len(l.buckets) >= maxOrgBuckets {
			l.forgetIdle(now)
		}
		b = &orgBucket{tokens: l.burst, at: now}
		l.buckets[orgID] = b
	}
	b.tokens = min(l.burst, b.tokens+now.Sub(b.at).Seconds()*l.rate)
	b.at = now
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

const maxOrgBuckets = 100000

// forgetIdle drops buckets that have refilled completely: they hold no state.
func (l *OrgLimiter) forgetIdle(now time.Time) {
	for k, b := range l.buckets {
		if b.tokens+now.Sub(b.at).Seconds()*l.rate >= l.burst {
			delete(l.buckets, k)
		}
	}
}
