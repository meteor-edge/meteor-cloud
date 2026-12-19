package engine

import (
	"context"
	"encoding/json"
	"fmt"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"

	"meteorcloud/dataplane/internal/rules/dsl"
	"meteorcloud/dataplane/internal/rules/eval"
	"meteorcloud/dataplane/internal/rules/state"
)

const (
	appHeating = "app-heating"
	appOther   = "app-other"
)

// sendApp delivers an application event on stream.
func (h *harness) sendApp(id, app, device, stream string, at time.Duration, data string) {
	h.t.Helper()
	fields, err := eval.FlattenJSON([]byte(data))
	if err != nil {
		h.t.Fatal(err)
	}
	org := "org-1"
	if device == "dev-x" {
		org = "org-2"
	}
	if t := t0.Add(at); t.After(h.clock.Now()) {
		h.clock.Set(t)
	}
	if err := h.e.Handle(context.Background(), &eval.Event{ID: id, OrgID: org, DeviceID: device, ApplicationID: app,
		Kind: "telemetry", Stream: stream, Time: t0.Add(at), Fields: fields}); err != nil {
		h.t.Fatal(err)
	}
}

const heatingRule = `{"schema_version":1,"name":"Too hot","scope":{"type":"organization","application_id":"app-heating"},
	"source":{"streams":["heating.metrics"]},
	"condition":{"type":"comparison","field":"temperature_c","operator":"gt","value":30}}`

func TestAppRuleFiresAndResolves(t *testing.T) {
	h := newHarness(t, rule("r1", "org-1", heatingRule))
	h.sendApp("h1", appHeating, "dev-a", "heating.metrics", 0, `{"temperature_c":35}`)
	h.expect(tr{"dev-a", "firing", ""})
	h.sendApp("h2", appHeating, "dev-a", "heating.metrics", time.Minute, `{"temperature_c":21}`)
	h.expect(tr{"dev-a", "firing", ""}, tr{"dev-a", "resolved", "condition_cleared"})
}

func TestAppRuleIgnoresOtherApplicationsOrgsAndDeviceEvents(t *testing.T) {
	h := newHarness(t, rule("r1", "org-1", heatingRule))
	// Another application on the same stream name, a device event, another tenant.
	h.sendApp("o1", appOther, "dev-a", "heating.metrics", 0, `{"temperature_c":99}`)
	h.sendApp("d1", "", "dev-a", "heating.metrics", 0, `{"temperature_c":99}`)
	h.sendApp("x1", appHeating, "dev-x", "heating.metrics", 0, `{"temperature_c":99}`)
	h.expect()
}

func TestRuleWithoutApplicationReadsAnySourceOnItsStream(t *testing.T) {
	h := newHarness(t, rule("r1", "org-1", `{"schema_version":1,"name":"Any","scope":{"type":"organization"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"comparison","field":"temperature_c","operator":"gt","value":30}}`))
	h.sendApp("o1", appOther, "dev-a", "heating.metrics", 0, `{"temperature_c":99}`)
	h.expect(tr{"dev-a", "firing", ""})
}

// A busy application far ahead in time must not make the device's own metrics
// late, and its ids live in their own dedup window.
func TestAppEventsHaveTheirOwnWatermarkAndDedup(t *testing.T) {
	h := newHarness(t, rule("r1", "org-1", `{"schema_version":1,"name":"Mem","scope":{"type":"organization"},
		"condition":{"type":"comparison","field":"mem","operator":"gt","value":90}}`),
		rule("r2", "org-1", heatingRule))
	for i := 0; i < 200; i++ { // more than the 64 remembered ids, an hour ahead
		h.sendApp(idOf("a", i), appHeating, "dev-a", "heating.metrics", time.Hour+time.Duration(i)*time.Second, `{"temperature_c":20}`)
	}
	// The device's own metric, an hour behind the app, still counts.
	h.sendID("a000", "dev-a", time.Minute, `{"mem":95}`) // same id as an app event
	h.expect(tr{"dev-a", "firing", ""})
	cur, _ := h.store.LoadCursor(context.Background(), "dev-a")
	if cur == nil || !cur.Watermark.Equal(t0.Add(time.Minute)) || cur.WatermarkOf(appHeating).Before(t0.Add(time.Hour)) {
		t.Fatalf("cursor %+v", cur)
	}
	if !cur.SeenFrom(appHeating, "a199") || cur.SeenFrom(appHeating, "a000") || !cur.SeenFrom("", "a000") {
		t.Fatal("each source has its own 64 ids")
	}
}

// A rule over two applications' streams measures time against the newest of them,
// so an app behind the other is out of order for that rule, never time going back.
func TestRuleOverSeveralAppsUsesTheNewestOfThem(t *testing.T) {
	h := newHarness(t, rule("r1", "org-1", `{"schema_version":1,"name":"Hot 5m","scope":{"type":"organization"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"duration","duration":"5m","condition":{"type":"comparison","field":"temperature_c","operator":"gt","value":30}}}`))
	h.sendApp("a1", appHeating, "dev-a", "heating.metrics", time.Hour, `{"temperature_c":35}`)
	h.sendApp("b1", appOther, "dev-a", "heating.metrics", 0, `{"temperature_c":35}`) // an hour behind: late
	h.sendApp("a2", appHeating, "dev-a", "heating.metrics", time.Hour+6*time.Minute, `{"temperature_c":35}`)
	h.expect(tr{"dev-a", "firing", ""})
}

// reference picks the clocks of the streams that feed the rule (timers use it too).
func TestReferenceTime(t *testing.T) {
	compile := func(def string) *Rule {
		r, err := CompileRule(rule("r", "org-1", def), dsl.DefaultLimits())
		if err != nil {
			t.Fatal(err)
		}
		return r
	}
	cur := &state.Cursor{DeviceID: "dev-a"}
	cur.Record("", "meteor.telemetry", "d1", t0, t0)
	cur.Record(appHeating, "heating.metrics", "h1", t0.Add(time.Hour), t0)
	cur.Record(appOther, "heating.metrics", "o1", t0.Add(2*time.Hour), t0)
	// A newer event on a stream the rules do not read moves none of them.
	cur.Record(appHeating, "heating.debug", "h2", t0.Add(5*time.Hour), t0)
	device := compile(`{"schema_version":1,"name":"x","scope":{"type":"organization"},"condition":{"type":"comparison","field":"a","operator":"exists"}}`)
	one := compile(heatingRule)
	anyApp := compile(`{"schema_version":1,"name":"x","scope":{"type":"organization"},"source":{"streams":["heating.metrics"]},"condition":{"type":"comparison","field":"a","operator":"exists"}}`)
	if !device.reference(cur).Equal(t0) || !one.reference(cur).Equal(t0.Add(time.Hour)) || !anyApp.reference(cur).Equal(t0.Add(2*time.Hour)) {
		t.Fatalf("device %v, one app %v, any app %v", device.reference(cur), one.reference(cur), anyApp.reference(cur))
	}
}

// An absence rule for one application is not seeded on every device: only a device
// that has sent the application's events can be missing them.
func TestAppAbsenceIsNotSeededOnEveryDevice(t *testing.T) {
	h := newHarness(t)
	h.update(rule("r1", "org-1", `{"schema_version":1,"name":"Silent","scope":{"type":"organization","application_id":"app-heating"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"absence","duration":"10m"}}`))
	h.sendApp("a1", appHeating, "dev-a", "heating.metrics", time.Minute, `{"temperature_c":20}`)
	h.advance(30 * time.Minute)
	h.expect(tr{"dev-a", "firing", ""}) // dev-b never ran the app
}

// Editing an absence rule to name one application takes it off the devices that
// never sent that application's events: their alerts resolve for good.
func TestAbsenceRuleNarrowedToOneApplication(t *testing.T) {
	h := newHarness(t)
	h.update(rule("r1", "org-1", `{"schema_version":1,"name":"Silent","scope":{"type":"organization"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"absence","duration":"10m"}}`))
	h.sendApp("a1", appHeating, "dev-a", "heating.metrics", time.Minute, `{"temperature_c":20}`)
	h.advance(30 * time.Minute)
	h.expectPerDevice(tr{"dev-a", "firing", ""}, tr{"dev-b", "firing", ""})
	narrowed := rule("r1", "org-1", `{"schema_version":1,"name":"Silent","scope":{"type":"organization","application_id":"app-heating"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"absence","duration":"10m"}}`)
	narrowed.Version = 2
	h.update(narrowed)
	h.advance(40 * time.Minute)
	// dev-a goes on under the new condition (a changed rule starts a new episode).
	// Devices are reconciled in parallel: compare each device's own sequence.
	h.expectPerDevice(tr{"dev-a", "firing", ""}, tr{"dev-b", "firing", ""},
		tr{"dev-a", "resolved", ReasonUpdated}, tr{"dev-b", "resolved", ReasonNoDevice}, tr{"dev-a", "firing", ""})
}

// A rule on device metrics and an application stream judges each event by its own
// stream: an app whose clock runs ahead never makes the agent's metrics late.
func TestMixedRuleLatenessPerStream(t *testing.T) {
	h := newHarness(t)
	h.update(rule("r1", "org-1", `{"schema_version":1,"name":"Hot box","scope":{"type":"organization"},
		"source":{"streams":["meteor.device.metrics","heating.metrics"]},
		"condition":{"type":"comparison","field":"cpu","operator":"gt","value":90}}`))
	h.sendApp("a1", appHeating, "dev-a", "heating.metrics", 10*time.Minute, `{"temperature_c":20}`)
	h.sendID("d1", "dev-a", time.Minute, `{"cpu":95}`)
	late := func() float64 { return testutil.ToFloat64(h.e.metrics.EventsDropped.WithLabelValues("late")) }
	if n := late(); n != 0 {
		t.Fatalf("agent event dropped as late (%v)", n)
	}
	// An app event far behind its own stream is still late.
	h.sendApp("a2", appHeating, "dev-a", "heating.metrics", 2*time.Minute, `{"temperature_c":21}`)
	if n := late(); n != 1 {
		t.Fatalf("late app event: %v drops, want 1", n)
	}
}

// A device whose application list is full may have forgotten the application:
// editing the rule keeps its state rather than taking the device out.
func TestNarrowedRuleKeepsStateWhenApplicationsWereForgotten(t *testing.T) {
	h := newHarness(t)
	h.update(rule("r1", "org-1", `{"schema_version":1,"name":"Silent","scope":{"type":"organization"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"absence","duration":"10m"}}`))
	for i := 0; i < state.MaxApps; i++ {
		h.sendApp(idOf("f", i), idOf("app-", i), "dev-b", "heating.metrics", time.Minute, `{"temperature_c":20}`)
	}
	narrowed := rule("r1", "org-1", `{"schema_version":1,"name":"Silent","scope":{"type":"organization","application_id":"app-heating"},
		"source":{"streams":["heating.metrics"]},
		"condition":{"type":"absence","duration":"10m"}}`)
	narrowed.Version = 2
	h.update(narrowed)
	for _, x := range h.transitions(dsl.ActionAlert) {
		if x.device == "dev-b" && x.reason == ReasonNoDevice {
			t.Fatalf("dev-b retired although it may run the application: %v", h.transitions(dsl.ActionAlert))
		}
	}
}

// An absence rule for one application starts with any of its events on the device,
// also on a stream the rule does not read, and also after the rule was created
// when the device had sent the application's events before.
func TestAppAbsenceStartsWithAnyEventOfTheApplication(t *testing.T) {
	h := newHarness(t)
	h.update(rule("r1", "org-1", `{"schema_version":1,"name":"No heartbeat","scope":{"type":"organization","application_id":"app-heating"},
		"source":{"streams":["heating.heartbeat"]},
		"condition":{"type":"absence","duration":"10m"}}`))
	if !h.e.WantsStream("org-1", appHeating, "heating.debug") || h.e.WantsStream("org-1", appOther, "heating.debug") {
		t.Fatal("events of the application must reach the engine to start its absence rules")
	}
	h.sendApp("a1", appHeating, "dev-a", "heating.debug", time.Minute, `{"msg":"boot"}`)
	h.sendApp("o1", appOther, "dev-b", "heating.debug", time.Minute, `{"msg":"boot"}`)
	h.advance(30 * time.Minute)
	h.expect(tr{"dev-a", "firing", ""})
}

// The same holds for a platform rule (one that sees every organization).
func TestPlatformAppAbsenceStartsWithAnyEventOfTheApplication(t *testing.T) {
	h := newHarness(t)
	h.update(rule("p1", "", `{"schema_version":1,"name":"No heartbeat","scope":{"type":"platform","application_id":"app-heating"},
		"source":{"streams":["heating.heartbeat"]},
		"condition":{"type":"absence","duration":"10m"}}`))
	h.sendApp("a1", appHeating, "dev-a", "heating.debug", time.Minute, `{"msg":"boot"}`)
	h.advance(30 * time.Minute)
	h.expect(tr{"dev-a", "firing", ""})
}

// expectPerDevice compares the alert transitions of each device in order, but not
// their interleaving across devices.
func (h *harness) expectPerDevice(want ...tr) {
	h.t.Helper()
	by := func(list []tr) map[string][]tr {
		out := map[string][]tr{}
		for _, x := range list {
			out[x.device] = append(out[x.device], x)
		}
		return out
	}
	got := h.transitions(dsl.ActionAlert)
	if fmt.Sprint(by(got)) != fmt.Sprint(by(want)) {
		h.t.Fatalf("alert transitions:\n got %v\nwant %v", got, want)
	}
}

func TestReadsStream(t *testing.T) {
	rs := CompileSnapshot(&Snapshot{Version: "v", Devices: testDevices, Rules: []RuleRecord{rule("r1", "org-1", heatingRule)}}, dsl.DefaultLimits())
	if !rs.ReadsStream("org-1", "heating.metrics") || rs.ReadsStream("org-2", "heating.metrics") || rs.ReadsStream("org-1", "other") {
		t.Fatal("ReadsStream")
	}
	e := New(Config{}, state.NewMemory(), nil, nil, nil)
	defer e.Close()
	if !e.WantsStream("org-1", "", "other") {
		t.Fatal("before a snapshot the engine must take events (and report not ready)")
	}
	e.Apply(rs)
	if e.WantsStream("org-1", "", "other") || !e.WantsStream("org-1", "", "heating.metrics") {
		t.Fatal("WantsStream")
	}
}

func idOf(p string, i int) string {
	return p + string(rune('0'+i/100)) + string(rune('0'+i/10%10)) + string(rune('0'+i%10))
}

// A test run of a rule on an application stream treats a late event as production
// does: an event far behind the stream's newest one changes nothing.
func TestSimulateAppStreamDropsLateEvents(t *testing.T) {
	res, err := Simulate(context.Background(), SimRequest{
		Definition: json.RawMessage(`{"schema_version":1,"name":"Hot","scope":{"type":"organization"},
			"source":{"streams":["heating.metrics"]},
			"condition":{"type":"comparison","field":"temperature_c","operator":"gt","value":30}}`),
		Events: []SimEvent{
			{Time: t0.Add(30 * time.Minute), Data: json.RawMessage(`{"temperature_c":20}`)},
			{Time: t0.Add(time.Minute), Data: json.RawMessage(`{"temperature_c":40}`)},
		},
	}, dsl.DefaultLimits(), false)
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range res.Steps {
		if s.Phase != "normal" || len(s.Transitions) > 0 {
			t.Fatalf("late event changed the rule: %+v", res.Steps)
		}
	}
}
