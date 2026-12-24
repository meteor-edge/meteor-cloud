package profile

import (
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	"meteorcloud/bridge/internal/thing"
)

// ThingsBoard IoT Gateway (thingsboard/tb-gateway). It is pointed at the local
// broker as if that were a ThingsBoard server and publishes its gateway API:
//
//	v1/gateway/telemetry  {"<device>": [{"ts": 1700000000000, "values": {"t": 21.5}}, {"h": 40}]}
//	v1/gateway/connect    {"device": "<device>", "type": "<profile>"}
//	v1/gateway/disconnect {"device": "<device>"}
//	v1/gateway/attributes {"<device>": {"serial": "A1"}}
//
// The gateway does not say which protocol a device uses, so BRIDGE_THINGSBOARD_GATEWAY_PROTOCOL
// (modbus, opcua, bacnet, ...) names it; the thing key is "<protocol>:<device>".
// Its own statistics (v1/devices/me/...) are ignored. The gateway sends no
// data until its server answers the getSessionLimits RPC, so the bridge
// answers it (Replies) with no limits.
type thingsBoard struct {
	protocol string
}

func init() {
	Register("thingsboard-gateway", func(s Settings) (Profile, error) {
		p := s.Get("PROTOCOL", "modbus")
		if !thing.ValidProtocol(p) {
			return nil, fmt.Errorf("BRIDGE_THINGSBOARD_GATEWAY_PROTOCOL %q must be a short lowercase name, for example modbus or opcua", p)
		}
		return &thingsBoard{protocol: p}, nil
	})
}

func (*thingsBoard) Name() string { return "thingsboard-gateway" }

func (*thingsBoard) Filters() []string {
	return []string{"v1/gateway/telemetry", "v1/gateway/connect", "v1/gateway/disconnect", "v1/gateway/attributes", "v1/devices/me/#"}
}

func (p *thingsBoard) Map(in Input) ([]thing.Message, error) {
	switch in.Topic {
	case "v1/gateway/telemetry":
		return p.telemetry(in)
	case "v1/gateway/connect", "v1/gateway/disconnect":
		return p.connect(in)
	case "v1/gateway/attributes":
		return p.attributes(in)
	}
	return nil, ErrIgnored
}

func (p *thingsBoard) telemetry(in Input) ([]thing.Message, error) {
	var body map[string][]map[string]any
	if err := json.Unmarshal(in.Payload, &body); err != nil {
		return nil, fmt.Errorf("telemetry is not {device: [readings]}: %w", err)
	}
	var out []thing.Message
	var problems []string
	for _, device := range sortedKeys(body) {
		for _, reading := range body[device] {
			at, sourceTime := in.Received, false
			values := reading
			if ts, ok := reading["ts"]; ok {
				t, ok := parseTime(ts, "unix_ms")
				if !ok {
					// Only this reading is bad: the others of the payload are kept.
					problems = append(problems, fmt.Sprintf("device %q: ts %v is not milliseconds", device, ts))
					continue
				}
				at, sourceTime = t, true
				v, _ := reading["values"].(map[string]any)
				values = v
			}
			values = scalars(values)
			if len(values) == 0 {
				continue
			}
			m := thing.New(thing.KindTelemetry, p.protocol, "thingsboard-gateway", device, at, values)
			m.Data.Thing.Name = device
			m.SourceTime = sourceTime
			m.ID = thing.StableID("tb", m)
			out = append(out, m)
		}
	}
	if len(problems) > 0 {
		return out, &PartialError{Problems: problems}
	}
	return out, nil
}

func (p *thingsBoard) connect(in Input) ([]thing.Message, error) {
	var body struct {
		Device string `json:"device"`
		Type   string `json:"type"`
	}
	if err := json.Unmarshal(in.Payload, &body); err != nil || body.Device == "" {
		return nil, fmt.Errorf("connect message without device")
	}
	event := "thing.connected"
	if in.Topic == "v1/gateway/disconnect" {
		event = "thing.disconnected"
	}
	values := map[string]any{"connected": event == "thing.connected"}
	if body.Type != "" {
		values["device_profile"] = body.Type
	}
	m := thing.New(thing.KindEvent, p.protocol, "thingsboard-gateway", body.Device, in.Received, values)
	m.Type, m.Data.Type = event, event
	m.Data.Thing.Name = body.Device
	m.ID = thing.StableID("tb", m)
	return []thing.Message{m}, nil
}

func (p *thingsBoard) attributes(in Input) ([]thing.Message, error) {
	var body map[string]map[string]any
	if err := json.Unmarshal(in.Payload, &body); err != nil {
		return nil, fmt.Errorf("attributes are not {device: {name: value}}: %w", err)
	}
	var out []thing.Message
	for _, device := range sortedKeys(body) {
		values := scalars(body[device])
		if len(values) == 0 {
			continue
		}
		m := thing.New(thing.KindEvent, p.protocol, "thingsboard-gateway", device, in.Received, values)
		m.Type, m.Data.Type = "thing.attributes", "thing.attributes"
		m.Data.Thing.Name = device
		m.ID = thing.StableID("tb", m)
		out = append(out, m)
	}
	return out, nil
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// sessionLimits is the answer to getSessionLimits: no rate limits.
var sessionLimits = []byte(`{"rateLimits":{"messages":"0:0,","telemetryMessages":"0:0,","telemetryDataPoints":"0:0,"},"maxInflightMessages":100,"maxPayloadSize":65536}`)

// Replies answers the gateway's getSessionLimits request.
func (*thingsBoard) Replies(in Input) []Reply {
	const prefix = "v1/devices/me/rpc/request/"
	id, ok := strings.CutPrefix(in.Topic, prefix)
	if !ok || id == "" || strings.ContainsAny(id, "/+#") {
		return nil
	}
	var req struct {
		Method string `json:"method"`
	}
	if json.Unmarshal(in.Payload, &req) != nil || req.Method != "getSessionLimits" {
		return nil
	}
	return []Reply{{Topic: "v1/devices/me/rpc/response/" + id, Payload: sessionLimits}}
}
