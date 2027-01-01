package profile

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"meteorcloud/bridge/internal/thing"
)

// Zigbee2MQTT (koenkk/zigbee2mqtt) with its JSON output, under the base topic
// (BRIDGE_ZIGBEE2MQTT_BASE_TOPIC, default zigbee2mqtt):
//
//	zigbee2mqtt/bridge/devices           [{"ieee_address": "0x00…", "friendly_name": "kitchen", "definition": {"model": "…", "vendor": "…"}}] (retained)
//	zigbee2mqtt/bridge/event             {"type": "device_joined", "data": {"friendly_name": "…", "ieee_address": "0x00…"}}
//	zigbee2mqtt/<name>                   {"temperature": 21.5, "humidity": 40, "battery": 97, "linkquality": 120}
//	zigbee2mqtt/<name>/availability      {"state": "online"} (or the text online/offline)
//
// The thing key is "zigbee:<IEEE address>", which stays the same when the
// device is renamed. The device list maps names to addresses. Until the first
// one has come, messages are held (up to zigbeeHold) and sent after it, since the
// broker may replay other retained topics first; a name not in the list (a
// group) is used as it is. Other bridge topics and set/get requests are ignored.
//
// The reader asks for the list again at every connect (StateTopics), since the
// broker replays retained topics only to a new session.
type zigbee2MQTT struct {
	base string

	mu      sync.Mutex
	listed  bool
	devices map[string]zigbeeDevice // by friendly name
	held    []zigbeeMessage
	flushed bool // the last Map returned the held messages
}

// zigbeeMessage is a message whose thing is known by name only.
type zigbeeMessage struct {
	kind, event, name string
	received          time.Time
	values            map[string]any
}

// zigbeeHold is how many messages are held for the device list, which fits the app's memory
// limit (64 MB); later ones are keyed by name.
const zigbeeHold = 5000

type zigbeeDevice struct {
	IEEE  string
	Model string
}

func init() {
	Register("zigbee2mqtt", func(s Settings) (Profile, error) {
		base := strings.Trim(s.Get("BASE_TOPIC", "zigbee2mqtt"), "/")
		if err := ValidFilter(base + "/#"); err != nil || strings.ContainsAny(base, "+#") {
			return nil, fmt.Errorf("BRIDGE_ZIGBEE2MQTT_BASE_TOPIC %q is not a topic", base)
		}
		return &zigbee2MQTT{base: base, devices: map[string]zigbeeDevice{}}, nil
	})
}

func (*zigbee2MQTT) Name() string { return "zigbee2mqtt" }

func (p *zigbee2MQTT) Filters() []string { return []string{p.base + "/#"} }

// StateTopics is the device list: names change while the bridge is away.
func (p *zigbee2MQTT) StateTopics() []string { return []string{p.base + "/bridge/devices"} }

// Values Zigbee2MQTT adds that are about itself, not the device.
var zigbeeSkip = map[string]bool{"update": true, "update_available": true, "last_seen": true, "elapsed": true}

// Map also returns the held messages once the device list is there, with every
// message until Kept says they are on disk.
func (p *zigbee2MQTT) Map(in Input) ([]thing.Message, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.flushed = false
	msgs, err := p.mapOne(in)
	if !p.listed || len(p.held) == 0 || (err != nil && !errors.Is(err, ErrIgnored)) {
		return msgs, err
	}
	p.flushed = true
	out := make([]thing.Message, 0, len(p.held)+len(msgs))
	for _, h := range p.held {
		m := p.message(h)
		m.SourceTime = true // its time was kept with it, so a repeat has the same id
		out = append(out, m)
	}
	return append(out, msgs...), nil
}

// Kept drops the held messages the last Map returned.
func (p *zigbee2MQTT) Kept() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.flushed {
		p.flushed, p.held = false, nil
	}
}

func (p *zigbee2MQTT) mapOne(in Input) ([]thing.Message, error) {
	rest, ok := strings.CutPrefix(in.Topic, p.base+"/")
	if !ok || rest == "" {
		return nil, ErrIgnored
	}
	switch {
	case rest == "bridge/devices":
		return p.deviceList(in.Payload)
	case rest == "bridge/event":
		return p.event(in)
	case strings.HasPrefix(rest, "bridge/"):
		return nil, ErrIgnored
	}
	if name, ok := strings.CutSuffix(rest, "/availability"); ok {
		if name == "" {
			return nil, ErrIgnored
		}
		return p.availability(in, name)
	}
	last := rest[strings.LastIndex(rest, "/")+1:]
	if last == "set" || last == "get" || strings.Contains(rest, "/set/") {
		return nil, ErrIgnored // requests to Zigbee2MQTT, not readings
	}
	var body map[string]any
	if err := json.Unmarshal(in.Payload, &body); err != nil {
		if strings.HasSuffix(rest, "/action") {
			// A button press again as plain text, for Home Assistant; it was in the reading too.
			return nil, ErrIgnored
		}
		return nil, fmt.Errorf("%s is not a JSON object (set Zigbee2MQTT's output to json): %w", in.Topic, err)
	}
	for key := range zigbeeSkip {
		delete(body, key)
	}
	values := scalars(body)
	if len(values) == 0 {
		return nil, ErrIgnored
	}
	return p.emit(zigbeeMessage{kind: thing.KindTelemetry, name: rest, received: in.Received, values: values})
}

// emit maps one message, or holds it while the device list has not come.
func (p *zigbee2MQTT) emit(h zigbeeMessage) ([]thing.Message, error) {
	if _, known := p.devices[h.name]; !known && !p.listed && len(p.held) < zigbeeHold {
		p.held = append(p.held, h)
		return nil, ErrIgnored
	}
	return []thing.Message{p.message(h)}, nil
}

func (p *zigbee2MQTT) message(h zigbeeMessage) thing.Message {
	device := p.devices[h.name]
	native := h.name
	if device.IEEE != "" {
		native = device.IEEE
	}
	m := thing.New(h.kind, "zigbee", "zigbee2mqtt", native, h.received, h.values)
	m.Data.Thing.Name = h.name
	m.Data.Thing.Model = device.Model
	if h.event != "" {
		m.Type, m.Data.Type = h.event, h.event
	}
	m.ID = thing.StableID("z2m", m)
	return m
}

func (p *zigbee2MQTT) deviceList(payload []byte) ([]thing.Message, error) {
	var list []struct {
		IEEE         string `json:"ieee_address"`
		FriendlyName string `json:"friendly_name"`
		Type         string `json:"type"`
		Definition   *struct {
			Model  string `json:"model"`
			Vendor string `json:"vendor"`
		} `json:"definition"`
	}
	if err := json.Unmarshal(payload, &list); err != nil {
		return nil, fmt.Errorf("bridge/devices is not a device list: %w", err)
	}
	devices := make(map[string]zigbeeDevice, len(list))
	for _, d := range list {
		if d.FriendlyName == "" || d.Type == "Coordinator" {
			continue
		}
		device := zigbeeDevice{IEEE: strings.ToLower(d.IEEE)}
		if d.Definition != nil {
			device.Model = strings.TrimSpace(d.Definition.Vendor + " " + d.Definition.Model)
		}
		devices[d.FriendlyName] = device
	}
	p.devices, p.listed = devices, true
	return nil, ErrIgnored
}

// Device events that say something about a device; the others (interview progress) are ignored.
var zigbeeEvents = map[string]string{
	"device_joined":    "thing.joined",
	"device_leave":     "thing.left",
	"device_announce":  "thing.announced",
	"device_interview": "thing.interviewed",
}

func (p *zigbee2MQTT) event(in Input) ([]thing.Message, error) {
	var body struct {
		Type string `json:"type"`
		Data struct {
			FriendlyName string `json:"friendly_name"`
			IEEE         string `json:"ieee_address"`
			Status       string `json:"status"`
			Definition   *struct {
				Model  string `json:"model"`
				Vendor string `json:"vendor"`
			} `json:"definition"`
		} `json:"data"`
	}
	if err := json.Unmarshal(in.Payload, &body); err != nil {
		return nil, fmt.Errorf("bridge/event is not an event: %w", err)
	}
	event, ok := zigbeeEvents[body.Type]
	if !ok || body.Data.FriendlyName == "" {
		return nil, ErrIgnored
	}
	if body.Type == "device_interview" && body.Data.Status != "successful" {
		return nil, ErrIgnored
	}
	if body.Data.IEEE != "" {
		device := p.devices[body.Data.FriendlyName]
		device.IEEE = strings.ToLower(body.Data.IEEE)
		if body.Data.Definition != nil {
			device.Model = strings.TrimSpace(body.Data.Definition.Vendor + " " + body.Data.Definition.Model)
		}
		p.devices[body.Data.FriendlyName] = device // the next device list has it too
	}
	return p.emit(zigbeeMessage{kind: thing.KindEvent, event: event, name: body.Data.FriendlyName, received: in.Received, values: map[string]any{"event": body.Type}})
}

func (p *zigbee2MQTT) availability(in Input, name string) ([]thing.Message, error) {
	state := strings.TrimSpace(string(in.Payload))
	var body struct {
		State string `json:"state"`
	}
	if json.Unmarshal(in.Payload, &body) == nil && body.State != "" {
		state = body.State
	}
	if state != "online" && state != "offline" {
		return nil, fmt.Errorf("availability %q is not online or offline", state)
	}
	event := "thing.connected"
	if state == "offline" {
		event = "thing.disconnected"
	}
	return p.emit(zigbeeMessage{kind: thing.KindEvent, event: event, name: name, received: in.Received, values: map[string]any{"connected": state == "online"}})
}
