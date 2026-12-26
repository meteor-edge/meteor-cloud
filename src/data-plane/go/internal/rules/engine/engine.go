// Package engine runs compiled rules over normalized events: candidate selection,
// deduplication, ordering, evaluation, the alert state machine, timers and the
// action outbox. It knows nothing about brokers, NATS or HTTP; an adapter turns
// whatever transport delivers into eval.Event and calls Handle.
package engine

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"meteorcloud/dataplane/internal/rules/dsl"
	"meteorcloud/dataplane/internal/rules/eval"
	"meteorcloud/dataplane/internal/rules/state"
)

// ErrPermanent marks an event that can never be processed (malformed). The
// transport should terminate it instead of redelivering.
var ErrPermanent = errors.New("event cannot be processed")

// ErrNotReady means no rule snapshot has been loaded yet.
var ErrNotReady = errors.New("rule engine has no snapshot yet")

// ErrStale means another worker already evaluated the device with a newer version of a
// rule than this worker has loaded. Retry after the next snapshot.
var ErrStale = errors.New("rule snapshot is older than the stored state")

// Transition kinds.
const (
	TransitionFiring   = "firing"
	TransitionResolved = "resolved"
)

// Resolve reasons.
const (
	ReasonCleared  = "condition_cleared"
	ReasonUpdated  = "rule_updated"
	ReasonRemoved  = "rule_removed"
	ReasonNoDevice = "device_out_of_scope"
)

// Transition is one alert lifecycle change decided by the engine.
type Transition struct {
	Kind        string             `json:"transition"`
	Reason      string             `json:"reason,omitempty"`
	Episode     int64              `json:"episode"`
	Fingerprint string             `json:"fingerprint,omitempty"`
	At          time.Time          `json:"at"`
	EventID     string             `json:"event_id,omitempty"`
	Values      map[string]float64 `json:"values,omitempty"`
	// combine is how the episode put its devices together, when the rule says otherwise now.
	combine string
}

// ActionPayload is what the outbox carries to the dispatcher for one action.
type ActionPayload struct {
	RuleID         string     `json:"rule_id"`
	RuleVersion    int        `json:"rule_version"`
	RuleName       string     `json:"rule_name"`
	OrganizationID string     `json:"organization_id"`
	DeviceID       string     `json:"device_id"`         // empty when the rule watches its devices as one
	Combine        string     `json:"combine,omitempty"` // average or total, with an empty device
	Severity       string     `json:"severity"`
	Transition     Transition `json:"event"`
	Action         dsl.Action `json:"action"`
}

// Config tunes the engine.
type Config struct {
	Stripes      int           // device lock stripes
	CommitBatch  int           // evaluations per group commit
	CommitLinger time.Duration // how long a group commit waits to fill
	Retries      int           // re-evaluations after an optimistic-lock conflict
	TimerLease   time.Duration // how long a claimed timer is hidden from other workers
	TimerBatch   int           // timers claimed per scheduler pass
	TimerEvery   time.Duration // scheduler pass interval
	TimerWorkers int           // timers evaluated at once
	// NotifyWait holds notifications back this long, so the dispatcher can put devices
	// that change together into one message. 0 sends at once.
	NotifyWait time.Duration
	Limits     dsl.Limits
}

func (c *Config) defaults() {
	if c.Stripes <= 0 {
		c.Stripes = 1024
	}
	if c.CommitBatch <= 0 {
		c.CommitBatch = 500
	}
	if c.CommitLinger <= 0 {
		c.CommitLinger = 20 * time.Millisecond
	}
	if c.Retries <= 0 {
		c.Retries = 3
	}
	if c.TimerLease <= 0 {
		c.TimerLease = 30 * time.Second
	}
	if c.TimerBatch <= 0 {
		c.TimerBatch = 500
	}
	if c.TimerEvery <= 0 {
		c.TimerEvery = time.Second
	}
	if c.TimerWorkers <= 0 {
		c.TimerWorkers = 16
	}
	if c.Limits.MaxNodes == 0 {
		c.Limits = dsl.DefaultLimits()
	}
}

// Engine evaluates rules. It is safe for concurrent use.
type Engine struct {
	cfg     Config
	store   state.Store
	clock   Clock
	metrics *Metrics
	log     *slog.Logger
	rules   atomic.Pointer[RuleSet]
	locks   *stripes
	commits *committer
	counted firingSet
	started startedSet
}

// startedSet remembers which application absence rules were already checked on
// which devices for the current snapshot (a new snapshot checks again).
type startedSet struct {
	mu      sync.Mutex
	version string
	seen    map[state.Key]bool
}

const maxStarted = 200000

func (s *startedSet) has(rs *RuleSet, r *Rule, device string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.version != rs.Version {
		return false
	}
	return s.seen[state.Key{RuleID: r.ID, DeviceID: device}]
}

func (s *startedSet) add(rs *RuleSet, r *Rule, device string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.seen == nil || s.version != rs.Version || len(s.seen) >= maxStarted {
		s.version, s.seen = rs.Version, map[state.Key]bool{}
	}
	s.seen[state.Key{RuleID: r.ID, DeviceID: device}] = true
}

// New creates an engine. Call Close to stop its committer.
func New(cfg Config, store state.Store, clock Clock, metrics *Metrics, log *slog.Logger) *Engine {
	cfg.defaults()
	if clock == nil {
		clock = SystemClock
	}
	if metrics == nil {
		metrics = NewMetrics(nil)
	}
	if log == nil {
		log = slog.New(slog.DiscardHandler)
	}
	return &Engine{cfg: cfg, store: store, clock: clock, metrics: metrics, log: log,
		locks: newStripes(cfg.Stripes), commits: newCommitter(store, metrics, cfg.CommitBatch, cfg.CommitLinger)}
}

// Close stops the committer. In-flight Handle calls fail.
func (e *Engine) Close() { e.commits.close() }

// Rules returns the current rule set (nil before the first snapshot).
func (e *Engine) Rules() *RuleSet { return e.rules.Load() }

// Ready reports whether a snapshot is loaded.
func (e *Engine) Ready() bool { return e.rules.Load() != nil }

// Apply installs a compiled snapshot and returns the previous one.
func (e *Engine) Apply(rs *RuleSet) *RuleSet {
	old := e.rules.Swap(rs)
	e.metrics.ActiveRules.Set(float64(rs.Len()))
	e.metrics.RuleLoadErrors.Set(float64(len(rs.Errors)))
	e.metrics.SnapshotAge.Set(float64(e.clock.Now().Unix()))
	for _, re := range rs.Errors {
		e.log.Warn("rule refused", "rule_id", logSafe(re.RuleID), "error", logSafe(re.Error))
	}
	return old
}

// WantsStream reports whether an enabled rule reads the stream for the
// organization, or an absence rule waits for the application (any of its events
// starts it); an event it does not want is counted as dropped ("no_rules").
// Before the first snapshot it says yes, so Handle reports ErrNotReady.
func (e *Engine) WantsStream(orgID, applicationID, stream string) bool {
	rs := e.rules.Load()
	if rs == nil || rs.ReadsStream(orgID, stream) || len(rs.AppAbsenceRules(orgID, applicationID)) > 0 {
		return true
	}
	e.metrics.EventsReceived.Inc()
	e.metrics.EventsDropped.WithLabelValues("no_rules").Inc()
	return false
}

// Handle evaluates one event. nil means the event is fully processed (or was a
// duplicate, or is not relevant) and may be acknowledged. An error wrapping
// ErrPermanent must not be retried; any other error should be retried later.
func (e *Engine) Handle(ctx context.Context, ev *eval.Event) error {
	start := time.Now()
	e.metrics.EventsReceived.Inc()
	if e.rules.Load() == nil {
		return ErrNotReady
	}
	if ev.ID == "" || ev.OrgID == "" || ev.DeviceID == "" || ev.Time.IsZero() {
		e.metrics.EventsDropped.WithLabelValues("invalid").Inc()
		return fmt.Errorf("%w: event id, organization, device and time are required", ErrPermanent)
	}
	err := e.handleLocked(ctx, ev)
	if err == nil {
		err = e.startAppAbsence(ctx, ev)
	}
	if err != nil {
		if errors.Is(err, ErrStale) {
			return err
		}
		e.metrics.StateErrors.WithLabelValues("commit").Inc()
		e.log.Error("rule evaluation not committed", "organization_id", logSafe(ev.OrgID), "device_id", logSafe(ev.DeviceID),
			"event_id", logSafe(ev.ID), "error", logSafe(err.Error()))
		return err
	}
	e.metrics.EventsEvaluated.Inc()
	e.metrics.EvalLatency.Observe(time.Since(start).Seconds())
	return nil
}

func (e *Engine) handleLocked(ctx context.Context, ev *eval.Event) error {
	unlock := e.locks.lock(ev.DeviceID)
	defer unlock()
	var err error
	for attempt := 0; attempt <= e.cfg.Retries; attempt++ {
		// Under the lock and again for every attempt: a queued event must not write what
		// an older snapshot says.
		dev, cands := e.candidates(e.rules.Load(), ev)
		if len(cands) == 0 {
			return nil
		}
		if err = e.process(ctx, ev, dev, cands); !errors.Is(err, state.ErrConflict) {
			break
		}
		e.metrics.Conflicts.Inc()
	}
	return err
}

// StartAppAbsence starts the event's application absence rules on its device
// without evaluating the event (for an event whose payload cannot be read).
func (e *Engine) StartAppAbsence(ctx context.Context, ev *eval.Event) error {
	if e.rules.Load() == nil {
		return ErrNotReady
	}
	if ev.ID == "" || ev.OrgID == "" || ev.DeviceID == "" || ev.ApplicationID == "" {
		return nil
	}
	return e.startAppAbsence(ctx, ev)
}

// startAppAbsence starts the absence rules for the event's application on its
// device: an application's absence is watched only where the application runs,
// from its first event there (on any stream) after the rule exists. Each rule and
// device is checked once per snapshot; Tick creates the state.
func (e *Engine) startAppAbsence(ctx context.Context, ev *eval.Event) error {
	rs := e.rules.Load()
	rules := rs.AppAbsenceRules(ev.OrgID, ev.ApplicationID)
	if len(rules) == 0 {
		return nil
	}
	dev, ok := rs.Device(ev.DeviceID)
	if !ok || dev.OrganizationID != ev.OrgID {
		return nil
	}
	for _, r := range rules {
		if !r.Matches(dev) || e.started.has(rs, r, dev.ID) {
			continue
		}
		states, err := e.store.LoadStates(ctx, dev.ID, []string{r.ID})
		if err != nil {
			e.metrics.StateErrors.WithLabelValues("load").Inc()
			return err
		}
		if st := states[r.ID]; st == nil || st.Retired() {
			if err := e.Tick(ctx, state.Timer{RuleID: r.ID, DeviceID: dev.ID, OrgID: dev.OrganizationID, Due: e.clock.Now()}); err != nil {
				return err
			}
		}
		e.started.add(rs, r, dev.ID)
	}
	return nil
}

// candidates returns the device and the rules that evaluate the event. None: the event
// is dropped, counted by reason.
func (e *Engine) candidates(rs *RuleSet, ev *eval.Event) (*Device, []*Rule) {
	dev, ok := rs.Device(ev.DeviceID)
	if !ok {
		e.metrics.EventsDropped.WithLabelValues("unknown_device").Inc()
		return nil, nil
	}
	if dev.OrganizationID != ev.OrgID {
		// Never evaluate an event against another tenant's rules.
		e.metrics.EventsDropped.WithLabelValues("organization_mismatch").Inc()
		e.log.Warn("event organization does not own the device", "organization_id", logSafe(ev.OrgID),
			"device_id", logSafe(ev.DeviceID), "event_id", logSafe(ev.ID))
		return nil, nil
	}
	cands := rs.Candidates(dev, ev.Stream, ev.ApplicationID)
	if len(cands) == 0 {
		e.metrics.EventsDropped.WithLabelValues("no_rules").Inc()
	}
	return dev, cands
}

func (e *Engine) process(ctx context.Context, ev *eval.Event, dev *Device, cands []*Rule) error {
	cur, err := e.store.LoadCursor(ctx, ev.DeviceID)
	if err != nil {
		e.metrics.StateErrors.WithLabelValues("load").Inc()
		return err
	}
	if cur == nil {
		cur = &state.Cursor{DeviceID: ev.DeviceID, OrgID: ev.OrgID}
	}
	if cur.SeenFrom(ev.ApplicationID, ev.ID) {
		e.metrics.EventsDropped.WithLabelValues("duplicate").Inc()
		return nil
	}
	batch := &state.Batch{Cursor: cur}
	wall := e.clock.Now()
	var single []*Rule
	var ids []string
	for _, r := range cands {
		if r.Combined() {
			batch.Members = append(batch.Members, members(r, dev, ev, r.streamReference(cur, ev.Stream), wall)...)
			continue
		}
		single = append(single, r)
		ids = append(ids, r.ID)
	}
	states, err := e.store.LoadStates(ctx, ev.DeviceID, ids)
	if err != nil {
		e.metrics.StateErrors.WithLabelValues("load").Inc()
		return err
	}
	var trans []pending
	for _, r := range single {
		// Lateness is measured against the event's own stream (an app's clock never
		// makes the agent's metrics late, or the other way round); the rule's clock
		// (newest of every stream it reads) never moves back.
		ref := r.reference(cur)
		ooo := ev.Time.Before(ref)
		frontier := ev.Time
		if ooo {
			frontier = ref
		}
		if ev.Time.Before(r.streamReference(cur, ev.Stream).Add(-r.Def.LateBy())) {
			e.metrics.EventsDropped.WithLabelValues("late").Inc()
			continue
		}
		st, isNew := states[r.ID], false
		if st == nil {
			st, isNew = e.newState(r, dev, wall), true
		}
		if st.RuleVersion > r.Version {
			return ErrStale
		}
		before := snapshotOf(st)
		ts := e.reconcileVersion(st, r, frontier)
		out := r.Prog.Evaluate(eval.Input{Event: ev, Now: frontier, OutOfOrder: ooo,
			LateTolerance: r.Def.LateBy(), ActivatedAt: st.ActivatedAt}, st.Nodes)
		ts = append(ts, e.advance(st, r, out, frontier, ev, ooo)...)
		e.countOutcome(out)
		e.planTimer(st, out, false, batch)
		if len(ts) > 0 || isNew || snapshotOf(st) != before {
			st.LastEvaluated = wall
			st.LastEventID = ev.ID
			batch.States = append(batch.States, st)
		}
		for _, t := range ts {
			trans = append(trans, pending{r, st, t})
		}
	}
	cur.Record(ev.ApplicationID, ev.Stream, ev.ID, ev.Time, wall)
	e.enqueue(batch, trans)
	if err := e.commits.commit(ctx, batch); err != nil {
		return err
	}
	e.afterCommit(trans)
	return nil
}

type pending struct {
	rule *Rule
	st   *state.RuleState
	t    Transition
}

func (e *Engine) newState(r *Rule, dev *Device, now time.Time) *state.RuleState {
	return &state.RuleState{RuleID: r.ID, DeviceID: dev.ID, OrgID: dev.OrganizationID, RuleVersion: r.Version,
		ConditionHash: r.Hash, Phase: state.PhaseNormal, PhaseSince: now, ActivatedAt: now, Nodes: eval.State{}}
}

// snapshotOf serializes a state for change detection, ignoring bookkeeping fields,
// so an evaluation that changes nothing writes nothing.
func snapshotOf(st *state.RuleState) string {
	c := *st
	c.LastEvaluated, c.LastEventID, c.Version = time.Time{}, "", 0
	b, _ := json.Marshal(&c)
	return string(b)
}

// reconcileVersion handles a rule that changed since the state was written. A
// presentation-only change keeps the state; a changed condition, scope or source
// discards it deliberately and resolves an open alert with reason rule_updated.
func (e *Engine) reconcileVersion(st *state.RuleState, r *Rule, now time.Time) []Transition {
	st.RuleVersion = r.Version
	if st.ConditionHash == r.Hash {
		return nil
	}
	var out []Transition
	if st.Phase == state.PhaseFiring {
		out = append(out, Transition{Kind: TransitionResolved, Reason: ReasonUpdated, Episode: st.Episode, At: now, combine: st.Combine})
	}
	st.ConditionHash = r.Hash
	st.Nodes, st.LastValues = eval.State{}, nil // they may be of devices the rule no longer covers
	st.Phase, st.PhaseSince, st.ActiveAlerts, st.CooldownUntil = state.PhaseNormal, now, 0, time.Time{}
	st.ActivatedAt = now
	return out
}

// merged is old with the newer readings over it; neither map is changed.
func merged(old, newer map[string]float64) map[string]float64 {
	if len(old) == 0 {
		return newer
	}
	out := maps.Clone(old)
	maps.Copy(out, newer)
	return out
}

// advance runs the alert state machine for one evaluation.
func (e *Engine) advance(st *state.RuleState, r *Rule, out eval.Output, now time.Time, ev *eval.Event, ooo bool) []Transition {
	var ts []Transition
	eventID := ""
	if ev != nil {
		eventID = ev.ID
	}
	fire := func() {
		values := out.Values
		if ev == nil && st.Phase == state.PhasePending {
			// A timer carries no readings; the ones that kept the rule pending caused this.
			values = merged(st.LastValues, out.Values)
		}
		st.Episode++
		st.Phase, st.PhaseSince, st.ActiveAlerts = state.PhaseFiring, now, 1
		st.LastValues = values
		ts = append(ts, Transition{Kind: TransitionFiring, Episode: st.Episode, At: now, EventID: eventID, Values: values})
	}
	if st.Phase == state.PhaseCooldown && !now.Before(st.CooldownUntil) {
		st.Phase, st.PhaseSince, st.CooldownUntil = state.PhaseNormal, now, time.Time{}
	}
	switch st.Phase {
	case state.PhaseNormal:
		if out.Fire {
			fire()
		} else if out.Pending {
			st.Phase, st.PhaseSince = state.PhasePending, now
			st.LastValues = out.Values
		}
	case state.PhasePending:
		if out.Fire {
			fire()
		} else if !out.Pending {
			st.Phase, st.PhaseSince = state.PhaseNormal, now
		} else if ev != nil && !ooo {
			st.LastValues = merged(st.LastValues, out.Values)
		}
	case state.PhaseFiring:
		resolve := !out.Fire
		if out.Resolve != nil { // hysteresis: only the resolve condition closes the alert
			resolve = *out.Resolve && !out.Fire
		}
		if resolve {
			st.LastValues = merged(st.LastValues, out.Values)
			ts = append(ts, Transition{Kind: TransitionResolved, Reason: ReasonCleared, Episode: st.Episode, At: now, EventID: eventID, Values: out.Values})
			st.ActiveAlerts = 0
			if cd := r.Def.Cooldown.D(); cd > 0 {
				st.Phase, st.PhaseSince, st.CooldownUntil = state.PhaseCooldown, now, now.Add(cd)
			} else {
				st.Phase, st.PhaseSince = state.PhaseNormal, now
			}
		} else if mode, max := r.Def.Mode(); mode == dsl.ModePerEvent && out.Fire && ev != nil && !ooo && st.ActiveAlerts < max {
			st.ActiveAlerts++
			ts = append(ts, Transition{Kind: TransitionFiring, Episode: st.Episode, Fingerprint: ev.ID, At: now, EventID: ev.ID, Values: out.Values})
		}
	}
	return ts
}

func (e *Engine) countOutcome(out eval.Output) {
	switch {
	case out.Fire:
		e.metrics.Evaluations.WithLabelValues("fire").Inc()
	case out.Pending:
		e.metrics.Evaluations.WithLabelValues("pending").Inc()
	default:
		e.metrics.Evaluations.WithLabelValues("clear").Inc()
	}
}

// planTimer keeps at most one stored timer per rule and device. A later deadline
// does not rewrite an earlier stored timer: that timer fires early, re-evaluates
// and reschedules. So an absence rule writes its timer once per silence, not on
// every event.
func (e *Engine) planTimer(st *state.RuleState, out eval.Output, isTick bool, b *state.Batch) {
	want := out.Deadline
	if st.Phase == state.PhaseCooldown && !combinedSubject(st.RuleID, st.DeviceID) {
		want = minTime(want, st.CooldownUntil)
	}
	key := st.Key()
	switch {
	case want.IsZero():
		if isTick && !st.TimerDue.IsZero() {
			b.TimersClear = append(b.TimersClear, key)
			st.TimerDue = time.Time{}
		}
	case isTick || st.TimerDue.IsZero() || want.Before(st.TimerDue):
		b.TimersSet = append(b.TimersSet, state.Timer{RuleID: st.RuleID, DeviceID: st.DeviceID, OrgID: st.OrgID, Due: want})
		st.TimerDue = want
	}
}

func minTime(a, b time.Time) time.Time {
	if a.IsZero() {
		return b
	}
	if b.IsZero() || a.Before(b) {
		return a
	}
	return b
}

// IdempotencyKey identifies one action for one transition. Replays of the same
// transition produce the same key, which the outbox stores uniquely.
func IdempotencyKey(ruleID, deviceID string, t Transition, actionIndex int) string {
	k := fmt.Sprintf("%s:%s:%d:%s", ruleID, deviceID, t.Episode, t.Kind)
	if t.Fingerprint != "" {
		k += ":" + t.Fingerprint
	}
	if t.Reason == ReasonUpdated || t.Reason == ReasonRemoved || t.Reason == ReasonNoDevice {
		k += ":" + t.Reason
	}
	return fmt.Sprintf("%s:a%d", k, actionIndex)
}

func (e *Engine) enqueue(b *state.Batch, ts []pending) {
	for _, p := range ts {
		for i, a := range p.rule.Actions {
			if !contains(a.On, p.t.Kind) {
				continue
			}
			sev := a.Severity
			if sev == "" {
				sev = p.rule.Def.EffectiveSeverity()
			}
			body := ActionPayload{RuleID: p.rule.ID, RuleVersion: p.rule.Version, RuleName: p.rule.Def.Name,
				OrganizationID: p.st.OrgID, DeviceID: p.st.DeviceID, Severity: sev, Transition: p.t, Action: a}
			if combinedSubject(p.st.RuleID, p.st.DeviceID) {
				body.DeviceID, body.Combine = "", cmp.Or(p.t.combine, p.rule.Def.Scope.Combine)
			}
			payload, _ := json.Marshal(body)
			next := p.t.At
			if a.Type == dsl.ActionNotification {
				next = next.Add(e.cfg.NotifyWait)
			}
			b.Outbox = append(b.Outbox, state.OutboxItem{Key: IdempotencyKey(p.rule.ID, p.st.DeviceID, p.t, i),
				OrgID: p.st.OrgID, RuleID: p.rule.ID, RuleVersion: p.rule.Version, DeviceID: p.st.DeviceID,
				Transition: p.t.Kind, ActionType: a.Type, Target: a.IntegrationID, Payload: payload, Status: state.OutboxPending,
				NextAttempt: next, CreatedAt: e.clock.Now()})
		}
	}
}

// afterCommit counts and logs transitions, once they are durable.
func (e *Engine) afterCommit(ts []pending) {
	for _, p := range ts {
		e.metrics.Transitions.WithLabelValues(p.t.Kind).Inc()
		switch {
		case p.t.Kind == TransitionResolved:
			e.counted.remove(p.st.Key())
		case p.t.Fingerprint == "": // further alerts of an episode do not count again
			e.counted.add(p.st.Key())
		}
		for _, a := range p.rule.Actions {
			if contains(a.On, p.t.Kind) {
				e.metrics.ActionsQueued.WithLabelValues(a.Type).Inc()
			}
		}
		e.log.Info("alert transition", "organization_id", logSafe(p.st.OrgID), "device_id", logSafe(p.st.DeviceID),
			"rule_id", logSafe(p.rule.ID), "rule_version", p.rule.Version, "transition", p.t.Kind, "reason", p.t.Reason,
			"episode", p.t.Episode, "event_id", logSafe(p.t.EventID))
	}
	e.metrics.ActiveAlerts.Set(float64(e.counted.len()))
}

// logSafe keeps a value that came from outside on one log line.
func logSafe(s string) string {
	return strings.ReplaceAll(strings.ReplaceAll(s, "\n", " "), "\r", " ")
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}
