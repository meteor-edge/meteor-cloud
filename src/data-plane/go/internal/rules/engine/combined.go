package engine

import (
	"context"
	"math"
	"time"

	"meteorcloud/dataplane/internal/rules/dsl"
	"meteorcloud/dataplane/internal/rules/eval"
	"meteorcloud/dataplane/internal/rules/state"
)

// A combined rule (scope.combine) watches its devices as one. Events only store each
// device's latest value; one repeating timer per rule adds them up and evaluates the
// result like an event of a single device. The rule's own id stands in for the device id
// of its state, timer and actions, so everything else works on it unchanged.
//
// A total of the first few devices looks too low. So a rule that starts, or hears from its
// devices again after silence, waits until all have reported, at most CombineFresh.
const (
	// CombineEvery is how often the value of the devices together is taken.
	CombineEvery = 30 * time.Second
	// CombineFresh is how old a device's latest value may be to still count.
	CombineFresh = 15 * time.Minute
	// combineGap without an evaluation (no worker was running) makes the rule wait again.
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

// members are the values of an event that a combined rule reads; newest is the time of the
// newest event so far on its stream.
func members(r *Rule, dev *Device, ev *eval.Event, newest, wall time.Time) []state.Member {
	at := ev.Time
	if at.After(wall) {
		if at.Before(newest) && at.Sub(wall) > CombineEvery {
			return nil // late, which the time below would hide; closer to now, the clock was corrected
		}
		at = wall // a clock that runs ahead must not keep a value fresh
	}
	var out []state.Member
	for _, f := range r.fields {
		if n, ok := ev.Fields[f].Number(); ok {
			out = append(out, state.Member{RuleID: r.ID, Source: r.source, DeviceID: dev.ID, OrgID: dev.OrganizationID, Field: f, Value: n, At: at})
		}
	}
	return out
}

// combine is the average or total per field over the devices the rule covers now, and how
// many of those have a current value of every field, from after since.
func combine(rs *RuleSet, r *Rule, all []state.Member, now, since time.Time) (map[string]eval.Value, int) {
	values, per, reported := map[string][]float64{}, map[string]int{}, 0
	for _, m := range all {
		dev, ok := rs.Device(m.DeviceID)
		if !ok || !r.Matches(dev) || now.Sub(m.At) > CombineFresh {
			continue
		}
		values[m.Field] = append(values[m.Field], m.Value)
		if !m.At.After(since) {
			continue
		}
		if per[m.DeviceID]++; per[m.DeviceID] == len(r.fields) {
			reported++
		}
	}
	out := make(map[string]eval.Value, len(values))
	for f, vs := range values {
		out[f] = eval.Num(together(vs, r.Def.Scope.Combine == dsl.CombineAverage))
	}
	return out, reported
}

// together is the average or the total of the values, clamped as in eval: the stored state
// has no infinity.
func together(vs []float64, average bool) float64 {
	sum, n := 0.0, float64(len(vs))
	for _, v := range vs {
		sum += v
	}
	if average {
		if sum /= n; math.IsInf(sum, 0) { // only the total is too large
			sum = 0
			for _, v := range vs {
				sum += v / n
			}
		}
	}
	return max(-math.MaxFloat64, min(math.MaxFloat64, sum))
}

// tickCombined evaluates a combined rule once and sets its next evaluation.
func (e *Engine) tickCombined(ctx context.Context, rs *RuleSet, r *Rule, st *state.RuleState, t state.Timer) error {
	if st != nil && st.RuleVersion > r.Version {
		return ErrStale
	}
	devices := len(rs.MatchingDevices(r))
	if devices == 0 { // its timer starts again with the snapshot that has some
		if st == nil {
			return e.commits.commit(ctx, &state.Batch{TimersClear: []state.Key{{RuleID: t.RuleID, DeviceID: t.DeviceID}}})
		}
		return e.retire(ctx, st, r, ReasonNoDevice)
	}
	now := e.clock.Now()
	b := &state.Batch{}
	if st == nil {
		st = e.newState(r, &Device{ID: r.ID, OrganizationID: r.OrgID}, now)
	}
	if st.Retired() || st.MemberSource != r.source {
		st.WarmUntil, st.WarmFrom = now.Add(CombineFresh), time.Time{}
	} else if now.Sub(st.LastEvaluated) > combineGap {
		// Values from before the gap do not show that a device is back. It can have begun
		// just before the next evaluation.
		st.WarmUntil, st.WarmFrom = now.Add(CombineFresh), st.LastEvaluated.Add(CombineEvery)
	}
	if st.MemberSource != r.source {
		st.MemberSource = r.source
		b.MembersClear = append(b.MembersClear, state.MemberClear{RuleID: r.ID, Before: now.Add(-CombineFresh)})
	}
	ts := e.reconcileVersion(st, r, now)
	st.Combine = r.Def.Scope.Combine
	all, err := e.store.LoadMembers(ctx, r.ID, r.source)
	if err != nil {
		e.metrics.StateErrors.WithLabelValues("load").Inc()
		return err
	}
	out := eval.Output{}
	fields, reported := combine(rs, r, all, now, st.WarmFrom)
	if len(fields) == 0 {
		// Nobody reports: the last outcome stands, and once they do it waits for all again.
		st.WarmUntil = now.Add(CombineFresh)
	} else if reported >= devices || !now.Before(st.WarmUntil) {
		st.WarmUntil, st.WarmFrom = time.Time{}, time.Time{}
		ev := &eval.Event{OrgID: r.OrgID, DeviceID: r.ID, Stream: r.Def.SourceStreams()[0], Time: now, Fields: fields}
		out = r.Prog.Evaluate(eval.Input{Event: ev, Now: now, LateTolerance: r.Def.LateBy(), ActivatedAt: st.ActivatedAt}, st.Nodes)
		ts = append(ts, e.advance(st, r, out, now, ev, false)...)
		e.countOutcome(out)
	}
	// Not earlier for a condition that is due: every evaluation adds a value to the windows,
	// so they must be evenly spaced.
	out.Deadline = now.Add(CombineEvery)
	for _, m := range all {
		if old := now.Add(-combineKeep); m.At.Before(old) {
			b.MembersClear = append(b.MembersClear, state.MemberClear{RuleID: r.ID, Before: old})
			break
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
func (e *Engine) seedCombined(ctx context.Context, rs *RuleSet, r *Rule) error {
	if len(rs.MatchingDevices(r)) == 0 {
		return nil
	}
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
