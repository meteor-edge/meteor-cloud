package main

import (
	"math"
	"testing"
	"time"
)

func TestMessageIDMatchesThePythonSimulator(t *testing.T) {
	// uuid.uuid5(NAMESPACE, "dev-1/heating.metrics/2026-12-19T10:00:00+00:00") in sim.py
	at := time.Date(2026, 12, 19, 10, 0, 0, 0, time.UTC)
	if got := messageID("dev-1", metricsStream, at); got != "cd80598f-c336-52e2-9af9-13b3fced27f5" {
		t.Fatalf("got %s", got)
	}
}

func TestHeatPumpStaysPlausible(t *testing.T) {
	start := time.Date(2026, 12, 19, 0, 0, 0, 0, time.UTC)
	for index := 0; index < 5; index++ {
		pump := newHeatPump("device-"+string(rune('a'+index)), index, start, false)
		starts := 0
		for at := start.Add(time.Minute); at.Before(start.Add(48 * time.Hour)); at = at.Add(time.Minute) {
			r, change := pump.step(at)
			if change == "compressor_start" {
				starts++
			}
			if r.RoomTemperatureC < 5 || r.RoomTemperatureC > 35 || r.PowerKW < 0 || r.PowerKW > 6.1 ||
				r.Phases["l1"]+r.Phases["l2"]+r.Phases["l3"] != int(math.Round(r.PowerKW*1000)) {
				t.Fatalf("device %d at %s: implausible %+v", index, at, r)
			}
		}
		if starts == 0 {
			t.Fatalf("device %d never started its compressor", index)
		}
	}
}
