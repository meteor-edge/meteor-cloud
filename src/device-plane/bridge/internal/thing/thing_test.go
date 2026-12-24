package thing

import (
	"regexp"
	"strings"
	"testing"
	"time"
)

func TestSegment(t *testing.T) {
	segRE := regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,61}$`)
	kept := []string{"0x00158d0001a2b3c4", "boiler-1", "a_b"}
	for _, in := range kept {
		if got := Segment(in); got != in {
			t.Errorf("Segment(%q) = %q, want it unchanged", in, got)
		}
	}
	changed := []string{"Boiler PLC #1", "__x__", "", "Ä", "Tank A", "Tank.A", "tank a", strings.Repeat("a", 100), strings.Repeat("a", 99)}
	seen := map[string]string{}
	for _, in := range changed {
		got := Segment(in)
		if !segRE.MatchString(got) {
			t.Errorf("Segment(%q) = %q is not a stream segment", in, got)
		}
		if other, ok := seen[got]; ok {
			t.Errorf("%q and %q share the segment %q", in, other, got)
		}
		seen[got] = in
	}
	// A native id that looks like a changed one gets its own segment.
	if Segment("boiler-1-e493ff66") == Segment("Boiler 1") {
		t.Errorf("%q and %q share a segment", "boiler-1-e493ff66", "Boiler 1")
	}
	if got := Segment("Boiler PLC #1"); !strings.HasPrefix(got, "boiler-plc-1-") {
		t.Errorf("Segment keeps a readable name: %q", got)
	}
}

func TestForDevice(t *testing.T) {
	a, b := ForDevice("dev-a", "tb-123"), ForDevice("dev-b", "tb-123")
	if a == b || !strings.HasPrefix(a, "tb-") || len(a) > 64 || a != ForDevice("dev-a", "tb-123") {
		t.Fatalf("%q %q", a, b)
	}
}

func TestStableIDDependsOnContent(t *testing.T) {
	at := time.Date(2026, 12, 23, 10, 0, 0, 0, time.UTC)
	a := New(KindTelemetry, "zigbee", "z2m", "0x1", at, map[string]any{"t": 1.0, "h": 2.0})
	b := New(KindTelemetry, "zigbee", "z2m", "0x1", at, map[string]any{"h": 2.0, "t": 1.0})
	c := New(KindTelemetry, "zigbee", "z2m", "0x1", at, map[string]any{"t": 1.5})
	if StableID("z", a) != StableID("z", b) {
		t.Error("same values in another order must give the same id")
	}
	if StableID("z", a) == StableID("z", c) {
		t.Error("other values must give another id")
	}
	if id := StableID("z", a); len(id) > 64 {
		t.Errorf("id too long for the data API: %d", len(id))
	}
}

func TestValidate(t *testing.T) {
	m := New(KindTelemetry, "modbus", "tb", "plc", time.Now(), map[string]any{"t": 1.0})
	m.ID = StableID("tb", m)
	if err := m.Validate(); err != nil {
		t.Fatal(err)
	}
	bad := m
	bad.Data.Values = map[string]any{"x": strings.Repeat("a", MaxDataBytes)}
	if bad.Validate() == nil {
		t.Error("oversized data passed")
	}
	bad = m
	bad.Data.Thing.Protocol = "Modbus TCP"
	if bad.Validate() == nil {
		t.Error("bad protocol passed")
	}
}
