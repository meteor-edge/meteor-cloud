// Command heating-sim simulates the heat pumps of a few houses and publishes
// their data with the MeteorCloud Go SDK, one device-scoped credential per
// device, so each device's page in the console shows its own heating charts.
// It is the Go version of sdk/python/examples/heating-sim and uses the same
// streams, fields and message ids.
//
//	go run . --tokens ../../../python/examples/heating-sim/tokens --backfill 24
//
// Each *.token file (made by the Python example's setup.sh) is one device.
package main

import (
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"flag"
	"fmt"
	"log/slog"
	"math"
	"math/rand/v2"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	meteorcloud "github.com/meteor-edge/meteor-cloud/sdk/go"
)

const (
	metricsStream = "heating.metrics"
	eventsStream  = "heating.events"
	faultDevice   = 4 // the fifth device
	hysteresisC   = 0.4
	cop           = 3.0 // heat out per kW of electricity
)

// idNamespace matches the Python simulator, so both store the same history once.
var idNamespace = [16]byte{0x6f, 0x1c, 0x2d, 0x6e, 0x3b, 0x0a, 0x4c, 0x55, 0x9a, 0x43, 0x0e, 0x4d, 0x1f, 0x7c, 0x8a, 0x21}

// House is what makes each device different. It is derived from the device id,
// so a device keeps its character between runs.
type House struct {
	SetpointC, RatedKW, FlowTargetC float64
	LossKWPerK, CapacityKWhPerK     float64
	OutdoorMeanC, OutdoorSwingC     float64
	PhaseSplit                      [3]float64
	Faulty                          bool
}

func newRand(seed string) *rand.Rand {
	sum := sha256.Sum256([]byte(seed))
	return rand.New(rand.NewPCG(binary.BigEndian.Uint64(sum[:8]), binary.BigEndian.Uint64(sum[8:16])))
}

func uniform(r *rand.Rand, lo, hi float64) float64 { return lo + r.Float64()*(hi-lo) }

func houseFor(deviceID string, index int) House {
	r := newRand(deviceID)
	var split [3]float64
	total := 0.0
	for i := range split {
		split[i] = uniform(r, 0.8, 1.2)
		total += split[i]
	}
	for i := range split {
		split[i] /= total
	}
	return House{
		SetpointC:       round(19+3*float64(index)/4+uniform(r, -0.2, 0.2), 1),
		RatedKW:         round(uniform(r, 2, 6), 1),
		FlowTargetC:     round(uniform(r, 35, 55), 1),
		LossKWPerK:      uniform(r, 0.12, 0.25),
		CapacityKWhPerK: uniform(r, 2.5, 4.5),
		OutdoorMeanC:    uniform(r, -1, 6),
		OutdoorSwingC:   uniform(r, 3, 7),
		PhaseSplit:      split,
		Faulty:          index == faultDevice,
	}
}

func round(v float64, digits int) float64 {
	p := math.Pow(10, float64(digits))
	return math.Round(v*p) / p
}

// Reading is one heating.metrics message.
type Reading struct {
	FlowTemperatureC    float64        `json:"flow_temperature_c"`
	ReturnTemperatureC  float64        `json:"return_temperature_c"`
	RoomTemperatureC    float64        `json:"room_temperature_c"`
	OutdoorTemperatureC float64        `json:"outdoor_temperature_c"`
	PowerKW             float64        `json:"power_kw"`
	EnergyKWh           float64        `json:"energy_kwh"`
	Heating             bool           `json:"heating"`
	Phases              map[string]int `json:"phases"`
}

// HeatPump is the state of one device's heating, advanced in steps of simulated time.
type HeatPump struct {
	house      House
	rnd        *rand.Rand
	forceFault bool
	time       time.Time
	roomC      float64
	flowC      float64
	heating    bool
	fault      bool
	energyKWh  float64
}

func newHeatPump(deviceID string, index int, start time.Time, forceFault bool) *HeatPump {
	h := &HeatPump{house: houseFor(deviceID, index), rnd: newRand(deviceID + "-" + start.Format(time.RFC3339)), time: start}
	h.forceFault = forceFault && h.house.Faulty
	h.roomC = h.house.SetpointC + uniform(h.rnd, -0.6, 0.6)
	h.flowC = h.roomC + 3
	h.heating = h.roomC < h.house.SetpointC
	h.fault = h.forceFault
	h.energyKWh = round(uniform(h.rnd, 800, 6000), 3)
	return h
}

// outdoorC is a slow daily wave: coldest around 05:00 UTC, warmest around 17:00.
func (h *HeatPump) outdoorC(at time.Time) float64 {
	hours := float64(at.Hour()) + float64(at.Minute())/60 + float64(at.Second())/3600
	return h.house.OutdoorMeanC + h.house.OutdoorSwingC*math.Sin(2*math.Pi*(hours-11)/24)
}

// step advances to at and returns the reading and "compressor_start", "compressor_stop" or "".
func (h *HeatPump) step(at time.Time) (Reading, string) {
	dtS := math.Max(1, at.Sub(h.time).Seconds())
	dtH := dtS / 3600
	h.time = at
	house := h.house
	outdoor := h.outdoorC(at) + h.rnd.NormFloat64()*0.15

	if house.Faulty && !h.forceFault {
		// A fault starts now and then and lasts a while: about 10 % of the time overall.
		if h.fault && h.rnd.Float64() < math.Min(1, dtS/900) {
			h.fault = false
		} else if !h.fault && h.rnd.Float64() < math.Min(1, dtS/8100) {
			h.fault = true
		}
	}
	wasHeating := h.heating
	switch {
	case h.fault:
		h.heating = true // a stuck control keeps the compressor running
	case h.roomC < house.SetpointC-hysteresisC:
		h.heating = true
	case h.roomC > house.SetpointC+hysteresisC:
		h.heating = false
	}

	var powerKW, returnC, heatInKW float64
	if h.heating {
		// Colder outside: the compressor runs harder.
		load := 0.6 + 0.4*math.Min(1, math.Max(0, (15-outdoor)/20))
		powerKW = math.Min(6, math.Max(2, house.RatedKW*load*uniform(h.rnd, 0.95, 1.05)))
		if h.fault {
			// Circulation pump failed: the water overheats and little heat reaches the rooms.
			h.flowC += (78 - h.flowC) * (1 - math.Exp(-dtS/600))
			returnC = h.roomC + 3*uniform(h.rnd, 0.8, 1.2)
			heatInKW = powerKW * cop * 0.2
		} else {
			h.flowC += (house.FlowTargetC - h.flowC) * (1 - math.Exp(-dtS/600))
			returnC = h.flowC - (4+4*load)*uniform(h.rnd, 0.9, 1.1)
			heatInKW = powerKW * cop
		}
	} else {
		powerKW = 0.05 * uniform(h.rnd, 0.8, 1.2) // controller and circulation pump
		h.flowC += (h.roomC + 2 - h.flowC) * (1 - math.Exp(-dtS/1800))
		returnC = h.flowC - 1.5*uniform(h.rnd, 0.8, 1.2)
	}
	lossKW := house.LossKWPerK * (h.roomC - outdoor)
	h.roomC += (heatInKW - lossKW) * dtH / house.CapacityKWhPerK

	powerW := int(math.Round(powerKW * 1000))
	h.energyKWh = round(h.energyKWh+float64(powerW)/1000*dtH, 3)
	l1 := int(math.Round(float64(powerW) * house.PhaseSplit[0]))
	l2 := int(math.Round(float64(powerW) * house.PhaseSplit[1]))
	r := Reading{
		FlowTemperatureC:    round(h.flowC, 2),
		ReturnTemperatureC:  round(math.Max(returnC, h.roomC), 2),
		RoomTemperatureC:    round(h.roomC, 2),
		OutdoorTemperatureC: round(outdoor, 2),
		PowerKW:             float64(powerW) / 1000,
		EnergyKWh:           h.energyKWh,
		Heating:             h.heating,
		// Whole watts that add up to power_kw exactly.
		Phases: map[string]int{"l1": l1, "l2": l2, "l3": powerW - l1 - l2},
	}
	change := ""
	if h.heating != wasHeating {
		change = "compressor_stop"
		if h.heating {
			change = "compressor_start"
		}
	}
	return r, change
}

// messageID is a UUIDv5 of device, stream and time, like the Python simulator's,
// so publishing the same history twice stores it once.
func messageID(deviceID, stream string, at time.Time) string {
	h := sha1.New()
	h.Write(idNamespace[:])
	h.Write([]byte(deviceID + "/" + stream + "/" + at.UTC().Format("2006-01-02T15:04:05") + "+00:00"))
	var b [16]byte
	copy(b[:], h.Sum(nil))
	b[6] = 0x50 | b[6]&0x0f
	b[8] = 0x80 | b[8]&0x3f
	s := hex.EncodeToString(b[:])
	return s[0:8] + "-" + s[8:12] + "-" + s[12:16] + "-" + s[16:20] + "-" + s[20:]
}

type settings struct {
	endpoint     string
	interval     time.Duration
	fault        bool
	backfill     float64
	backfillStep time.Duration
}

type device struct {
	id     string
	index  int
	client *meteorcloud.Client
	seq    int64
	log    *slog.Logger
}

func (d *device) run(ctx context.Context, s settings) {
	now := time.Now().UTC().Truncate(time.Second)
	start := now
	if s.backfill > 0 {
		start = now.Add(-time.Duration(s.backfill * float64(time.Hour)))
	}
	pump := newHeatPump(d.id, d.index, start, s.fault)
	d.log.Info("device ready", "setpoint_c", pump.house.SetpointC, "heat_pump_kw", pump.house.RatedKW,
		"flow_target_c", pump.house.FlowTargetC, "fault_mode", pump.house.Faulty)
	if s.backfill > 0 {
		d.backfill(ctx, pump, now, s.backfillStep)
	}
	tick := time.NewTicker(s.interval)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
		at := time.Now().UTC().Truncate(time.Second)
		reading, change := pump.step(at)
		// A publish that fails has already been retried by the SDK; log it and keep simulating.
		_, err := d.client.Telemetry.PublishMessage(ctx, metricsStream, meteorcloud.Message{
			Data: reading, Time: at, Seq: meteorcloud.Seq(d.seq), ID: messageID(d.id, metricsStream, at)})
		if err == nil && change != "" {
			_, err = d.client.Events.PublishMessage(ctx, eventsStream, meteorcloud.Message{
				Data: map[string]string{"type": change}, Type: change, Time: at, ID: messageID(d.id, eventsStream, at)})
			d.log.Info(change)
		}
		if err != nil {
			if ctx.Err() == nil {
				d.log.Warn("reading not stored", "error", err)
			}
			continue
		}
		d.seq++
		d.log.Info("reading", "flow_c", reading.FlowTemperatureC, "room_c", reading.RoomTemperatureC,
			"power_kw", reading.PowerKW, "fault", pump.fault)
	}
}

// backfill publishes past readings with their own times, so charts have history at once.
func (d *device) backfill(ctx context.Context, pump *HeatPump, until time.Time, step time.Duration) {
	var metrics, events []meteorcloud.Message
	for at := pump.time.Add(step); !at.After(until) && ctx.Err() == nil; at = at.Add(step) {
		reading, change := pump.step(at)
		metrics = append(metrics, meteorcloud.Message{Data: reading, Time: at, Seq: meteorcloud.Seq(d.seq),
			ID: messageID(d.id, metricsStream, at)})
		d.seq++
		if change != "" {
			events = append(events, meteorcloud.Message{Data: map[string]string{"type": change}, Type: change, Time: at,
				ID: messageID(d.id, eventsStream, at)})
		}
	}
	// PublishMany sends 500 messages per request.
	for _, batch := range []struct {
		streams *meteorcloud.Streams
		name    string
		items   []meteorcloud.Message
	}{{d.client.Telemetry, metricsStream, metrics}, {d.client.Events, eventsStream, events}} {
		if len(batch.items) == 0 {
			continue
		}
		results, err := batch.streams.PublishMany(ctx, batch.name, batch.items)
		if err != nil {
			d.log.Warn("backfill not stored", "stream", batch.name, "messages", len(batch.items), "error", err)
			continue
		}
		rejected := 0
		for _, r := range results {
			if !r.OK() {
				rejected++
			}
		}
		if rejected > 0 {
			d.log.Warn("backfill messages rejected", "stream", batch.name, "rejected", rejected, "of", len(results))
		}
	}
	d.log.Info("backfilled", "readings", len(metrics), "events", len(events))
}

func envOr(name, def string) string {
	if v := strings.TrimSpace(os.Getenv(name)); v != "" {
		return v
	}
	return def
}

func main() {
	devices := flag.Int("devices", 0, "simulate only the first N devices (0: all token files)")
	backfill := flag.Float64("backfill", 0, "first publish this many past hours (at most 696)")
	backfillStep := flag.Int("backfill-step", 60, "seconds between past readings")
	tokens := flag.String("tokens", envOr("TOKENS_DIR", "tokens"), "folder of <device_id>.token files")
	flag.Parse()
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	interval, err := strconv.ParseFloat(envOr("PUBLISH_INTERVAL_SECONDS", "10"), 64)
	if err != nil || interval <= 0 {
		log.Error("PUBLISH_INTERVAL_SECONDS must be a positive number")
		os.Exit(2)
	}
	if *backfillStep <= 0 {
		log.Error("--backfill-step must be a positive number of seconds")
		os.Exit(2)
	}
	if *backfill < 0 || *backfill > 24*29 {
		log.Error("--backfill is 0 to 696 hours (the data API refuses readings older than 30 days)")
		os.Exit(2)
	}
	s := settings{endpoint: envOr("METEORCLOUD_ENDPOINT", "http://localhost:8082"), interval: time.Duration(interval * float64(time.Second)),
		fault: truthy(os.Getenv("FAULT")), backfill: *backfill, backfillStep: time.Duration(*backfillStep) * time.Second}

	files, _ := filepath.Glob(filepath.Join(*tokens, "*.token"))
	sort.Strings(files)
	if *devices > 0 && *devices < len(files) {
		files = files[:*devices]
	}
	if len(files) == 0 {
		log.Error("no token files: run sdk/python/examples/heating-sim/setup.sh first", "folder", *tokens)
		os.Exit(1)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	var wg sync.WaitGroup
	for i, file := range files {
		id := strings.TrimSuffix(filepath.Base(file), ".token")
		// The token comes from this device's file, even when METEORCLOUD_TOKEN is set.
		cfg, err := meteorcloud.ConfigFromLookup(func(name string) (string, bool) {
			switch name {
			case "METEORCLOUD_ENDPOINT":
				return s.endpoint, true
			case "METEORCLOUD_TOKEN":
				return "", false
			case "METEORCLOUD_TOKEN_FILE":
				return file, true
			}
			return os.LookupEnv(name)
		})
		if err != nil {
			log.Error("settings", "error", err)
			os.Exit(1)
		}
		client, err := meteorcloud.New(cfg, meteorcloud.WithLogger(log))
		if err != nil {
			log.Error("client", "device", id, "error", err)
			os.Exit(1)
		}
		defer client.Close()
		d := &device{id: id, index: i, client: client, log: log.With("device", id[:min(8, len(id))])}
		wg.Add(1)
		go func() { defer wg.Done(); d.run(ctx, s) }()
	}
	log.Info(fmt.Sprintf("simulating %d device(s), publishing to %s every %s", len(files), s.endpoint, s.interval))
	wg.Wait()
	log.Info("stopped")
}

func truthy(v string) bool {
	switch strings.ToLower(strings.TrimSpace(v)) {
	case "1", "true", "yes":
		return true
	}
	return false
}
