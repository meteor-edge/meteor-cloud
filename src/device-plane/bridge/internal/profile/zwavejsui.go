package profile

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"meteorcloud/bridge/internal/thing"
)

// Z-Wave JS UI (zwavejs/zwave-js-ui) with the gateway set to "ValueID topics"
// with node ids (not names) and "ValueID" payloads, which is how the MeteorHub
// app sets it. Under the prefix (BRIDGE_ZWAVE_JS_UI_PREFIX, default zwave):
//
//	zwave/<node>/<cc>/<endpoint>/<property>[/<key>]  {"nodeId": 5, "commandClass": 49, "endpoint": 0, "property": "Air temperature", "propertyName": "Air temperature", "unit": "°C", "value": 21.3, "lastUpdate": 1766484000000}
//	zwave/<node>/status                              {"time": 1766484000000, "value": true, "status": "Alive", "nodeId": 5}
//	zwave/<node>/nodeinfo                            {"id": 5, "name": "Boiler room", "manufacturer": "…", "productLabel": "ZSE44", …}
//
// The thing key is "zwave:<node id>" (node ids are unique on one Z-Wave
// network; a stick with another network reuses them). The value is named after its command class and
// property, with the property key and the endpoint (above 0) added:
// "multilevel_sensor_air_temperature", "meter_value_electric_w_consumed_2". The gateway's own topics
// (_CLIENTS, _EVENTS), lastActive and set requests are ignored.
type zwaveJSUI struct {
	prefix string

	mu    sync.Mutex
	nodes map[int]zwaveNode
}

type zwaveNode struct {
	Name  string
	Model string
}

func init() {
	Register("zwave-js-ui", func(s Settings) (Profile, error) {
		prefix := strings.Trim(s.Get("PREFIX", "zwave"), "/")
		if err := ValidFilter(prefix + "/#"); err != nil || strings.ContainsAny(prefix, "+#") {
			return nil, fmt.Errorf("BRIDGE_ZWAVE_JS_UI_PREFIX %q is not a topic", prefix)
		}
		return &zwaveJSUI{prefix: prefix, nodes: map[int]zwaveNode{}}, nil
	})
}

func (*zwaveJSUI) Name() string { return "zwave-js-ui" }

func (p *zwaveJSUI) Filters() []string { return []string{p.prefix + "/#"} }

func (p *zwaveJSUI) Map(in Input) ([]thing.Message, error) {
	rest, ok := strings.CutPrefix(in.Topic, p.prefix+"/")
	if !ok {
		return nil, ErrIgnored
	}
	parts := strings.Split(rest, "/")
	node, err := strconv.Atoi(parts[0])
	if err != nil || node <= 0 {
		return nil, ErrIgnored // _CLIENTS, _EVENTS, or a node named topic we do not read
	}
	switch {
	case len(parts) == 2 && parts[1] == "status":
		return p.status(in, node)
	case len(parts) == 2 && parts[1] == "nodeinfo":
		return nil, p.nodeInfo(in.Payload, node)
	case len(parts) < 4 || parts[len(parts)-1] == "set":
		return nil, ErrIgnored // lastActive, and requests to Z-Wave JS UI
	}
	return p.value(in, node)
}

type zwaveValue struct {
	NodeID           int     `json:"nodeId"`
	CommandClass     int     `json:"commandClass"`
	CommandClassName string  `json:"commandClassName"`
	Endpoint         int     `json:"endpoint"`
	Property         any     `json:"property"`
	PropertyName     string  `json:"propertyName"`
	PropertyKey      any     `json:"propertyKey"`
	PropertyKeyName  string  `json:"propertyKeyName"`
	Unit             string  `json:"unit"`
	Value            any     `json:"value"`
	LastUpdate       float64 `json:"lastUpdate"`
	NodeName         string  `json:"nodeName"`
}

func (p *zwaveJSUI) value(in Input, node int) ([]thing.Message, error) {
	var v zwaveValue
	if err := json.Unmarshal(in.Payload, &v); err != nil {
		return nil, fmt.Errorf("%s is not a ValueID payload (set the gateway payload type to ValueID): %w", in.Topic, err)
	}
	name := valueName(v)
	if name == "" {
		return nil, fmt.Errorf("%s has no property", in.Topic)
	}
	values := scalars(map[string]any{name: v.Value})
	if len(values) == 0 {
		return nil, ErrIgnored // a list, or no value yet
	}
	at, fromSource := zwaveTime(v.LastUpdate, in.Received)
	m := p.message(thing.KindTelemetry, node, v.NodeName, at, values)
	if v.Unit != "" {
		m.Data.Units = map[string]string{name: v.Unit}
	}
	m.SourceTime = fromSource
	m.ID = thing.StableID("zw", m)
	return []thing.Message{m}, nil
}

// zwaveStatusAge is the oldest status time that is sent as it is: the data API
// takes 30 days (and no future), and the broker replays a status however old it is.
const zwaveStatusAge = 29 * 24 * time.Hour

// zwaveTime is the payload's own time (milliseconds), else when it arrived.
func zwaveTime(ms float64, received time.Time) (at time.Time, fromSource bool) {
	if ms > 0 {
		return time.UnixMilli(int64(ms)).UTC(), true
	}
	return received, false
}

var (
	notValueName = regexp.MustCompile(`[^a-z0-9]+`)
	camelCase    = regexp.MustCompile(`([a-z0-9])([A-Z])`)
)

// valueName names a value after its command class and property, so the same
// property in two command classes (currentValue in Binary and Multilevel
// Switch) are two values.
func valueName(v zwaveValue) string {
	class := v.CommandClassName
	if class == "" {
		class = "cc" + strconv.Itoa(v.CommandClass)
	}
	property := v.PropertyName
	if property == "" && v.Property != nil {
		property = fmt.Sprint(v.Property)
	}
	if property == "" {
		return ""
	}
	parts := []string{class, property}
	switch {
	case v.PropertyKeyName != "":
		parts = append(parts, v.PropertyKeyName)
	case v.PropertyKey != nil:
		parts = append(parts, fmt.Sprint(v.PropertyKey))
	}
	if v.Endpoint > 0 {
		parts = append(parts, strconv.Itoa(v.Endpoint))
	}
	name := strings.Trim(notValueName.ReplaceAllString(strings.ToLower(camelCase.ReplaceAllString(strings.Join(parts, "_"), "${1}_${2}")), "_"), "_")
	if len(name) > 64 {
		name = strings.TrimRight(name[:64], "_")
	}
	return name
}

func (p *zwaveJSUI) status(in Input, node int) ([]thing.Message, error) {
	var body struct {
		Value  *bool   `json:"value"`
		Status string  `json:"status"`
		Time   float64 `json:"time"`
	}
	if err := json.Unmarshal(in.Payload, &body); err != nil || body.Value == nil {
		return nil, fmt.Errorf("%s is not a node status", in.Topic)
	}
	event := "thing.connected"
	if !*body.Value {
		event = "thing.disconnected"
	}
	values := map[string]any{"connected": *body.Value}
	if body.Status != "" {
		values["status"] = strings.ToLower(body.Status)
	}
	at, fromSource := zwaveTime(body.Time, in.Received)
	if age := in.Received.Sub(at); age > zwaveStatusAge || age < -time.Minute {
		at, fromSource = in.Received, false // still the node's state, with a time the data API refuses
	}
	m := p.message(thing.KindEvent, node, "", at, values)
	m.Type, m.Data.Type = event, event
	m.SourceTime = fromSource
	m.ID = thing.StableID("zw", m)
	return []thing.Message{m}, nil
}

func (p *zwaveJSUI) nodeInfo(payload []byte, node int) error {
	var body struct {
		Name         string `json:"name"`
		Manufacturer string `json:"manufacturer"`
		ProductLabel string `json:"productLabel"`
	}
	if err := json.Unmarshal(payload, &body); err != nil {
		return fmt.Errorf("nodeinfo of node %d is not JSON: %w", node, err)
	}
	p.mu.Lock()
	p.nodes[node] = zwaveNode{Name: body.Name, Model: strings.TrimSpace(body.Manufacturer + " " + body.ProductLabel)}
	p.mu.Unlock()
	return ErrIgnored
}

func (p *zwaveJSUI) message(kind string, node int, name string, at time.Time, values map[string]any) thing.Message {
	p.mu.Lock()
	info := p.nodes[node]
	p.mu.Unlock()
	if name == "" {
		name = info.Name
	}
	m := thing.New(kind, "zwave", "zwave-js-ui", strconv.Itoa(node), at, values)
	m.Data.Thing.Name = name
	m.Data.Thing.Model = info.Model
	return m
}
