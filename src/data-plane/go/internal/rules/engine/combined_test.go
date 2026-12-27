package engine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strings"
	"testing"
	"time"

	"meteorcloud/dataplane/internal/rules/dsl"
	"meteorcloud/dataplane/internal/rules/eval"
	"meteorcloud/dataplane/internal/rules/state"
)

const totalPower = `{"schema_version":1,"name":"Power","scope":{"type":"organization","combine":"total"},
	"condition":{"type":"comparison","field":"power_kw","operator":"gt","value":100}}`

// every fires the timers each 30 s until to, sending each device's value every minute.
func (h *harness) every(from, to time.Duration, values map[string]float64) {
	h.t.Helper()
	for at := from; at <= to; at += 30 * time.Second {
		if at%time.Minute == 0 {
			for d, v := range values {
				h.send(d, at, fmt.Sprintf(`{"power_kw":%g}`, v))
			}
		}
		h.advance(at)
	}
}

func (h *harness) payloads() []ActionPayload {
	h.t.Helper()
	var out []ActionPayload
	for _, o := range h.store.Outbox() {
		var p ActionPayload
		if err := json.Unmarshal(o.Payload, &p); err != nil {
			h.t.Fatal(err)
		}
		out = append(out, p)
	}
	return out
}

func start(t *testing.T, def string) *harness {
	h := newHarness(t, rule("r1", "org-1", def))
	if err := h.e.Reconcile(context.Background(), h.e.Rules()); err != nil {
		t.Fatal(err)
	}
	return h
}

func TestCombinedTotalOpensOneAlert(t *testing.T) {
	h := start(t, totalPower)
	h.every(0, 4*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 30, "dev-x": 500}) // dev-x: another organization
	if n := len(h.payloads()); n != 0 {
		t.Fatalf("90 kW must not alert: %d actions", n)
	}
	h.every(5*time.Minute, 7*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 45})
	got := h.payloads()
	if len(got) != 1 {
		t.Fatalf("want one alert for all devices, got %d", len(got))
	}
	if p := got[0]; p.DeviceID != "" || p.Combine != "total" || p.Transition.Values["power_kw"] != 105 {
		t.Fatalf("payload %+v", p)
	}
	h.restart()
	h.every(8*time.Minute, 9*time.Minute, map[string]float64{"dev-a": 20, "dev-b": 45})
	if got = h.payloads(); len(got) != 2 || got[1].Transition.Kind != TransitionResolved || got[1].DeviceID != "" {
		t.Fatalf("want it resolved after the restart: %+v", got)
	}
}

func TestCombinedAverageOfAGroupInAWindow(t *testing.T) {
	h := start(t, `{"schema_version":1,"name":"Warm","scope":{"type":"device_type","device_type_id":"rpi","combine":"average"},
		"condition":{"type":"aggregate","function":"avg","field":"power_kw","window":"5m","operator":"gt","value":30}}`)
	h.every(0, 8*time.Minute, map[string]float64{"dev-a": 20, "dev-b": 38})
	if n := len(h.payloads()); n != 0 {
		t.Fatalf("an average of 29 must not alert: %d", n)
	}
	h.every(9*time.Minute, 16*time.Minute, map[string]float64{"dev-a": 24, "dev-b": 38})
	if got := h.payloads(); len(got) != 1 {
		t.Fatalf("an average of 31 for 5 minutes must alert once, got %d", len(got))
	}
}

// Below a limit: the first devices to report must not look like a low total, a silent
// device counts with its last value for 15 minutes, and then no longer.
func TestCombinedWaitsAndForgets(t *testing.T) {
	h := start(t, `{"schema_version":1,"name":"Low","scope":{"type":"organization","combine":"total"},
		"condition":{"type":"comparison","field":"power_kw","operator":"lt","value":50}}`)
	h.send("dev-a", 0, `{"power_kw":40}`)
	h.advance(30 * time.Second)
	h.every(time.Minute, 5*time.Minute, map[string]float64{"dev-a": 40, "dev-b": 30})
	h.every(6*time.Minute, 19*time.Minute, map[string]float64{"dev-a": 40})
	if n := len(h.payloads()); n != 0 {
		t.Fatalf("70 kW must not alert: %d", n)
	}
	h.every(20*time.Minute, 22*time.Minute, map[string]float64{"dev-a": 40})
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("dev-b silent for 15 minutes leaves 40 kW: %d", n)
	}
	// No worker for an hour: the values are old, so wait for the devices again.
	h.send("dev-a", 82*time.Minute, `{"power_kw":60}`)
	h.advance(82 * time.Minute)
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("nothing may change while the devices report again: %d", n)
	}
	h.every(83*time.Minute, 96*time.Minute, map[string]float64{"dev-a": 60})
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("dev-b may still report: %d", n)
	}
	h.every(97*time.Minute, 98*time.Minute, map[string]float64{"dev-a": 60})
	if n := len(h.payloads()); n != 2 {
		t.Fatalf("60 kW must resolve it after 15 minutes without dev-b: %d", n)
	}
}

func TestSwitchingBetweenEachAndCombined(t *testing.T) {
	h := start(t, totalPower)
	h.every(0, 4*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 60})
	single := rule("r1", "org-1", `{"schema_version":1,"name":"Power","scope":{"type":"organization"},
		"condition":{"type":"comparison","field":"power_kw","operator":"gt","value":50}}`)
	single.Version = 2
	h.update(single)
	got := h.payloads()
	if len(got) != 2 || got[1].Transition.Reason != ReasonUpdated || got[1].DeviceID != "" {
		t.Fatalf("the alert of all devices must close: %+v", got)
	}
	power, err := CompileRule(rule("r1", "org-1", totalPower), dsl.DefaultLimits())
	if err != nil {
		t.Fatal(err)
	}
	if ms, _ := h.store.LoadMembers(context.Background(), "r1", power.source); len(ms) != 0 {
		t.Fatalf("values left behind: %v", ms)
	}
	h.send("dev-a", 5*time.Minute, `{"power_kw":60}`)
	again := rule("r1", "org-1", totalPower)
	again.Version = 3
	h.update(again)
	got = h.payloads()
	if len(got) != 4 || got[3].DeviceID != "dev-a" || got[3].Transition.Kind != TransitionResolved {
		t.Fatalf("the device's own alert must close: %+v", got)
	}
	h.every(6*time.Minute, 10*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 60})
	if got = h.payloads(); len(got) != 5 || got[4].Transition.Episode != 2 {
		t.Fatalf("it must alert again as a new episode: %+v", got)
	}
	h.update() // the rule is gone
	if got = h.payloads(); len(got) != 6 || got[5].Transition.Reason != ReasonRemoved || got[5].DeviceID != "" {
		t.Fatalf("a removed rule closes its alert: %+v", got)
	}
}

func TestCombinedRuleTestReadsTheValueItself(t *testing.T) {
	req := SimRequest{Definition: json.RawMessage(totalPower)}
	for i, v := range []int{90, 120} {
		req.Events = append(req.Events, SimEvent{Time: t0.Add(time.Duration(i) * time.Minute), Data: json.RawMessage(fmt.Sprintf(`{"power_kw":%d}`, v))})
	}
	res, err := Simulate(context.Background(), req, dsl.DefaultLimits(), false)
	if err != nil {
		t.Fatal(err)
	}
	if last := res.Steps[len(res.Steps)-1]; last.Phase != state.PhaseFiring {
		t.Fatalf("steps %+v", res.Steps)
	}
}

const lowPower = `{"schema_version":1,"name":"Low","scope":{"type":"organization","combine":"total"},
	"condition":{"type":"comparison","field":"power_kw","operator":"lt","value":50}}`

// The broker was down while the worker kept running: the first device back is not the total.
func TestCombinedWaitsAgainAfterAnOutage(t *testing.T) {
	h := start(t, lowPower)
	both := map[string]float64{"dev-a": 40, "dev-b": 40}
	h.every(0, 5*time.Minute, both)
	h.every(6*time.Minute, 30*time.Minute, nil)
	h.every(31*time.Minute, 33*time.Minute, map[string]float64{"dev-a": 40})
	h.every(34*time.Minute, 36*time.Minute, both)
	if n := len(h.payloads()); n != 0 {
		t.Fatalf("80 kW before and after must not alert: %d", n)
	}
	h.every(37*time.Minute, 38*time.Minute, map[string]float64{"dev-a": 5, "dev-b": 5})
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("10 kW must alert: %d", n)
	}
}

func TestCombinedKeepsItsValuesWhenOnlyTheLimitChanges(t *testing.T) {
	h := start(t, lowPower)
	h.every(0, 3*time.Minute, map[string]float64{"dev-a": 30, "dev-b": 30})
	higher := rule("r1", "org-1", strings.Replace(lowPower, "50", "70", 1))
	higher.Version = 2
	h.update(higher)
	if got := h.payloads(); len(got) != 1 || got[0].Transition.Values["power_kw"] != 60 {
		t.Fatalf("60 kW is below 70 at once: %+v", got)
	}
	// A worker that still has another source stores its values apart.
	old, err := CompileRule(rule("r1", "org-1", strings.Replace(lowPower, `"condition"`, `"source":{"streams":["meteor.device.status"]},"condition"`, 1)), dsl.DefaultLimits())
	if err != nil {
		t.Fatal(err)
	}
	if err := h.store.CommitMany(context.Background(), []*state.Batch{{Members: []state.Member{
		{RuleID: "r1", Source: old.source, DeviceID: "dev-a", OrgID: "org-1", Field: "power_kw", Value: 900, At: t0.Add(4 * time.Minute)}}}})[0]; err != nil {
		t.Fatal(err)
	}
	h.every(4*time.Minute, 5*time.Minute, map[string]float64{"dev-a": 30, "dev-b": 30})
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("another source's 900 kW must not count: %d", n)
	}
}

func TestCombinedWithoutDevicesResolvesAndStartsAgain(t *testing.T) {
	h := start(t, totalPower)
	both := map[string]float64{"dev-a": 60, "dev-b": 60}
	h.every(0, 2*time.Minute, both)
	set := func(devices []Device) {
		h.snap = &Snapshot{Version: fmt.Sprint(len(devices), h.seq), Rules: h.snap.Rules, Devices: devices}
		rs := CompileSnapshot(h.snap, dsl.DefaultLimits())
		h.e.Apply(rs)
		if err := h.e.Reconcile(context.Background(), rs); err != nil {
			t.Fatal(err)
		}
	}
	set(testDevices[2:])
	h.advance(3 * time.Minute)
	if got := h.payloads(); len(got) != 2 || got[1].Transition.Reason != ReasonNoDevice {
		t.Fatalf("no device is left: %+v", got)
	}
	set(testDevices)
	h.every(4*time.Minute, 6*time.Minute, both)
	if got := h.payloads(); len(got) != 3 || got[2].Transition.Episode != 2 {
		t.Fatalf("its devices are back: %+v", got)
	}
}

// When nobody reports, nobody knows: the alert stays, also when the window has run empty.
func TestCombinedSilenceKeepsTheLastOutcome(t *testing.T) {
	h := start(t, `{"schema_version":1,"name":"High","scope":{"type":"organization","combine":"total"},
		"condition":{"type":"aggregate","function":"avg","field":"power_kw","window":"5m","operator":"gt","value":100}}`)
	h.every(0, 3*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 60})
	h.every(4*time.Minute, 60*time.Minute, nil)
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("silence must not resolve it: %d", n)
	}
}

func TestCombinedSumHasNoInfinity(t *testing.T) {
	h := start(t, totalPower)
	h.every(0, 2*time.Minute, map[string]float64{"dev-a": 1.7e308, "dev-b": 1.7e308})
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("want an alert that can be stored: %d", n)
	}
	st, _ := h.store.LoadStates(context.Background(), "r1", []string{"r1"})
	if _, err := json.Marshal(st["r1"]); err != nil {
		t.Fatal(err)
	}
}

// A worker was away for six minutes: what a device said before that does not show that it is back.
func TestCombinedWaitsForReportsFromAfterAGap(t *testing.T) {
	h := start(t, totalPower)
	h.every(0, 3*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 60})
	h.send("dev-b", 3*time.Minute+20*time.Second, `{"power_kw":60}`) // the worker stops right after
	h.send("dev-a", 9*time.Minute, `{"power_kw":10}`)
	h.advance(9 * time.Minute)
	h.every(10*time.Minute, 11*time.Minute, map[string]float64{"dev-a": 10})
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("dev-b has not reported again, so 70 kW may not resolve it: %d", n)
	}
	h.every(12*time.Minute, 13*time.Minute, map[string]float64{"dev-a": 10, "dev-b": 60})
	if n := len(h.payloads()); n != 2 {
		t.Fatalf("both are back with 70 kW: %d", n)
	}
}

// The older of two readings must not win because it arrives later.
func TestCombinedKeepsTheNewerReadingOfAFastClock(t *testing.T) {
	h := start(t, totalPower)
	h.send("dev-b", 0, `{"power_kw":10}`)
	for i, v := range []float64{120, 1} { // four, then three minutes ahead
		ev := &eval.Event{ID: fmt.Sprint("ahead", i), OrgID: "org-1", DeviceID: "dev-a", Kind: "telemetry", Stream: dsl.DefaultStream,
			Time: t0.Add(time.Duration(4-i) * time.Minute), Fields: map[string]eval.Value{"power_kw": eval.Num(v)}}
		h.clock.Set(t0.Add(time.Duration(i) * time.Second))
		if err := h.e.Handle(context.Background(), ev); err != nil {
			t.Fatal(err)
		}
	}
	h.advance(30 * time.Second)
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("the newest total is 130 kW: %d", n)
	}
}

// The end of a window must not add another value to it.
func TestCombinedWindowTakesOneValueEvery30Seconds(t *testing.T) {
	h := start(t, `{"schema_version":1,"name":"High","scope":{"type":"organization","combine":"total"},
		"condition":{"type":"aggregate","function":"avg","field":"power_kw","window":"1m","operator":"gt","value":60}}`)
	h.send("dev-a", 0, `{"power_kw":0}`)
	h.send("dev-b", 0, `{"power_kw":0}`)
	for at := time.Second; at < 2*time.Minute; at += time.Second { // values at 0:30, 1:00 and 1:30
		if at == 80*time.Second {
			h.send("dev-a", at, `{"power_kw":100}`)
		}
		h.advance(at)
	}
	if n := len(h.payloads()); n != 0 {
		t.Fatalf("0, 0 and 100 are 33 or 50 on average: %d", n)
	}
	h.advance(2 * time.Minute)
	if n := len(h.payloads()); n != 1 {
		t.Fatalf("0, 100 and 100 are 67 on average: %d", n)
	}
}

func TestCombinedChangeEndsTheOldEpisodeAsItWas(t *testing.T) {
	h := start(t, totalPower)
	h.every(0, 2*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 60})
	average := rule("r1", "org-1", strings.Replace(totalPower, `"total"`, `"average"`, 1))
	average.Version = 2
	h.update(average)
	if got := h.payloads(); len(got) != 2 || got[1].Transition.Reason != ReasonUpdated || got[1].Combine != "total" {
		t.Fatalf("the alert was on the total: %+v", got)
	}
	st, _ := h.store.LoadStates(context.Background(), "r1", []string{"r1"})
	if s := st["r1"]; s.RuleVersion != 2 || s.LastValues != nil {
		t.Fatalf("values of the old scope are left: %+v", s)
	}
}

// A worker that still has the version for single devices leaves the state of the newer one.
func TestStaleWorkerKeepsCombinedState(t *testing.T) {
	h := newHarness(t)
	combined := rule("r1", "org-1", totalPower)
	combined.Version = 2
	h.update(combined)
	h.every(0, 2*time.Minute, map[string]float64{"dev-a": 60, "dev-b": 60})
	old := rule("r1", "org-1", strings.Replace(totalPower, `,"combine":"total"`, "", 1))
	rs := CompileSnapshot(&Snapshot{Version: "old", Rules: []RuleRecord{old}, Devices: testDevices}, dsl.DefaultLimits())
	h.e.Apply(rs)
	if err := h.e.Reconcile(context.Background(), rs); err != nil {
		t.Fatal(err)
	}
	if err := h.e.Tick(context.Background(), state.Timer{RuleID: "r1", DeviceID: "r1", OrgID: "org-1"}); !errors.Is(err, ErrStale) {
		t.Fatalf("want a stale snapshot, got %v", err)
	}
	st, _ := h.store.LoadStates(context.Background(), "r1", []string{"r1"})
	if st["r1"].Phase != state.PhaseFiring {
		t.Fatalf("state %+v", st["r1"])
	}
}

func TestTogether(t *testing.T) {
	big := []float64{1.7e308, 1.7e308}
	if a, s := together(big, true), together(big, false); a != 1.7e308 || s != math.MaxFloat64 {
		t.Fatalf("average %g, total %g", a, s)
	}
	if a := together([]float64{20, 38}, true); a != 29 {
		t.Fatalf("average %g", a)
	}
}

// A clock that ran ahead and is right again: what the device says now counts.
func TestCombinedAfterAClockIsCorrected(t *testing.T) {
	for _, corrected := range []time.Duration{time.Second, 3 * time.Second} { // right, two seconds ahead
		t.Run(corrected.String(), func(t *testing.T) { testClockCorrected(t, corrected) })
	}
}

func testClockCorrected(t *testing.T, corrected time.Duration) {
	h := start(t, totalPower)
	h.send("dev-b", 0, `{"power_kw":10}`)
	h.advance(0)
	for i, at := range []time.Duration{4 * time.Minute, corrected} {
		ev := &eval.Event{ID: fmt.Sprint("fast", i), OrgID: "org-1", DeviceID: "dev-a", Kind: "telemetry", Stream: dsl.DefaultStream,
			Time: t0.Add(at), Fields: map[string]eval.Value{"power_kw": eval.Num([]float64{120, 1}[i])}}
		h.clock.Set(t0.Add(time.Duration(i) * time.Second))
		if err := h.e.Handle(context.Background(), ev); err != nil {
			t.Fatal(err)
		}
	}
	h.advance(30 * time.Second)
	if n := len(h.payloads()); n != 0 {
		t.Fatalf("it is 11 kW now: %d", n)
	}
}
