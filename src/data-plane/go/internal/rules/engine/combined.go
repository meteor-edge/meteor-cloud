package engine

import (
	"context"
	"time"

	"meteorcloud/dataplane/internal/rules/dsl"
	"meteorcloud/dataplane/internal/rules/eval"
	"meteorcloud/dataplane/internal/rules/state"
)

// A combined rule (scope.combine) watches its devices as one. Events only store each
// device's latest value; one repeating timer per rule adds them up and evaluates the
// result like an event of a single device. The rule's own id stands in for the device id
// of its state, timer and actions, so everything else works on it unchanged.
const (
	// CombineEvery is how often the value of the devices together is taken.
	CombineEvery = 30 * time.Second
	// CombineFresh is how old a device's latest value may be to still count.
	CombineFresh = 15 * time.Minute
	// combineWarm is how long a rule waits for its devices to report before it judges
	// them: a total of the first few would look too low.
	combineWarm = 2 * time.Minute
	// combineGap without an evaluation (no worker was running) starts the wait again.
	combineGap = 5 * time.Minute
	// combineKeep is how long values that no longer count are kept.
	combineKeep = 24 * time.Hour
)

// Combined reports whether the rule watches its devices as one.
func (r *Rule) Combined() bool { return r.Def.Scope.Combine != "" }

// combinedSubject reports whether a state or timer belongs to combined devices.
func combinedSubject(ruleID, deviceID string) bool { return ruleID == deviceID }

// watches reports whether the rule still keeps state under this id: a device in its
// scope, or its own id when it watches the devices as one.
func (rs *RuleSet) watches(r *Rule, id string) bool {
	if r.Combined() || combinedSubject(r.ID, id) {
		return r.Combined() && combinedSubject(r.ID, id)
	}
	dev, ok := rs.Device(id)
	return ok && r.Matches(dev)
}

// outOfScope is why state the rule no longer watches ends.
func outOfScope(r *Rule, id string) string {
	if r.Combined() || combinedSubject(r.ID, id) {
		return ReasonUpdated // the rule changed between single devices and all as one
	}
	return ReasonNoDevice
}

// members are the values of an event that a combined rule reads.
func members(r *Rule, dev *Device, ev *eval.Event, wall time.Time) []state.Member {
	at := ev.Time
	if at.After(wall) {
		at = wall // a clock that runs ahead must not keep a value fresh
	}
	var out []state.Member
	for _, f := range r.fields {
		if v, ok := ev.Fields[f]; ok && v.Kind == eval.KindNumber {
			out = append(out, state.Member{RuleID: r.ID, DeviceID: dev.ID, OrgID: dev.OrganizationID, Field: f, Value: v.Num, At: at})
		}
	}
	return out
}

// combine is the average or total per field over the devices the rule covers now.
func combine(rs *RuleSet, r *Rule, all []state.Member, now time.Time) map[string]eval.Value {
	sum, n := map[string]float64{}, map[string]int{}
	for _, m := range all {
		dev, ok := rs.Device(m.DeviceID)
		if !ok || !r.Matches(dev) || now.Sub(m.At) > CombineFresh {
			continue
		}
		sum[m.Field] += m.Value
		n[m.Field]++
	}
	out := make(map[string]eval.Value, len(sum))
	for f, s := range sum {
		if r.Def.Scope.Combine == dsl.CombineAverage {
			s /= float64(n[f])
		}
		out[f] = eval.Num(s)
	}
	return out
}

// tickCombined evaluates a combined rule once and sets its next evaluation.
func (e *Engine) tickCombined(ctx context.Context, rs *RuleSet, r *Rule, st *state.RuleState, t state.Timer) error {
	if st != nil && st.RuleVersion > r.Version {
		return ErrStale
	}
	now := e.clock.Now()
	b := &state.Batch{}
	if st == nil {
		st = e.newState(r, &Device{ID: r.ID, OrganizationID: r.OrgID}, now)
		st.WarmUntil = now.Add(combineWarm)
	} else if now.Sub(st.LastEvaluated) > combineGap {
		st.WarmUntil = now.Add(combineWarm)
	}
	changed := st.ConditionHash != r.Hash
	ts := e.reconcileVersion(st, r, now)
	if changed { // values of another source or field must not count
		st.WarmUntil = now.Add(combineWarm)
		b.MembersClear = append(b.MembersClear, state.MemberClear{RuleID: r.ID})
	}
	out := eval.Output{}
	if now.Before(st.WarmUntil) {
		out.Deadline = st.WarmUntil
	} else {
		all, err := e.store.LoadMembers(ctx, r.ID)
		if err != nil {
			e.metrics.StateErrors.WithLabelValues("load").Inc()
			return err
		}
		in := eval.Input{Now: now, LateTolerance: r.Def.LateBy(), ActivatedAt: st.ActivatedAt}
		if fields := combine(rs, r, all, now); len(fields) > 0 {
			in.Event = &eval.Event{OrgID: r.OrgID, DeviceID: r.ID, Stream: r.Def.SourceStreams()[0], Time: now, Fields: fields}
		} // else nobody reports: the last outcome stands, as for a silent device
		out = r.Prog.Evaluate(in, st.Nodes)
		ts = append(ts, e.advance(st, r, out, now, in.Event, false)...)
		e.countOutcome(out)
		out.Deadline = minTime(out.Deadline, now.Add(CombineEvery))
		for _, m := range all {
			if old := now.Add(-combineKeep); m.At.Before(old) {
				b.MembersClear = append(b.MembersClear, state.MemberClear{RuleID: r.ID, Before: old})
				break
			}
		}
	}
	st.LastEvaluated, st.TimerDue = now, t.Due
	e.planTimer(st, out, true, b)
	b.States = []*state.RuleState{st}
	var ps []pending
	for _, tr := range ts {
		ps = append(ps, pending{r, st, tr})
	}
	e.enqueue(b, ps)
	if err := e.commits.commit(ctx, b); err != nil {
		return err
	}
	e.afterCommit(ps)
	return nil
}

// seedCombined starts the timer of a combined rule that has no state yet.
func (e *Engine) seedCombined(ctx context.Context, r *Rule) error {
	states, err := e.store.LoadStates(ctx, r.ID, []string{r.ID})
	if err != nil {
		e.metrics.StateErrors.WithLabelValues("load").Inc()
		return err
	}
	if st := states[r.ID]; st != nil && !st.Retired() {
		return nil
	}
	return e.Tick(ctx, state.Timer{RuleID: r.ID, DeviceID: r.ID, OrgID: r.OrgID, Due: e.clock.Now()})
}
