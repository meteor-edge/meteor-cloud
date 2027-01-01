package profile

import (
	"encoding/json"
	"fmt"
	"strings"

	"meteorcloud/bridge/internal/thing"
)

// telegraf maps Telegraf's MQTT output (data_format json, one metric per message on
// telegraf/<plugin>):
//
//	{"name": "opcua", "fields": {"step_up": 121, "Quality": "... StatusGood (0x0)"},
//	 "tags": {"meteor_protocol": "opcua", "meteor_thing": "Press 7", "id": "ns=3;s=StepUp"},
//	 "timestamp": 1798043584000}
//
// The MeteorHub configuration tags every input with meteor_protocol and meteor_thing,
// which name the thing. A metric without them is the thing "<name>" of protocol
// "telegraf". Fields are the values, named "<metric>_<field>" when one thing gets
// several metrics (cpu, mem and system for the device). An OPC UA reading whose
// Quality is not good is dropped.
type telegraf struct{}

func init() {
	Register("telegraf", func(Settings) (Profile, error) { return telegraf{}, nil })
}

func (telegraf) Name() string { return "telegraf" }

func (telegraf) Filters() []string { return []string{"telegraf/#"} }

type telegrafMetric struct {
	Name      string            `json:"name"`
	Fields    map[string]any    `json:"fields"`
	Tags      map[string]string `json:"tags"`
	Timestamp float64           `json:"timestamp"`
}

func (telegraf) Map(in Input) ([]thing.Message, error) {
	var metric telegrafMetric
	if err := json.Unmarshal(in.Payload, &metric); err != nil {
		return nil, fmt.Errorf("telegraf metric is not JSON: %w", err)
	}
	if metric.Name == "" || len(metric.Fields) == 0 {
		return nil, fmt.Errorf("telegraf metric without name or fields")
	}
	at, ok := parseTime(metric.Timestamp, "unix_ms")
	if !ok {
		return nil, fmt.Errorf("telegraf metric %q: timestamp %v is not milliseconds (json_timestamp_units = \"1ms\")", metric.Name, metric.Timestamp)
	}
	protocol := metric.Tags["meteor_protocol"]
	if protocol == "" {
		protocol = "telegraf"
	}
	if !thing.ValidProtocol(protocol) {
		return nil, fmt.Errorf("telegraf metric %q: protocol %q is not valid", metric.Name, protocol)
	}
	device := metric.Tags["meteor_thing"]
	if device == "" {
		device = metric.Name
	}
	if quality, ok := metric.Fields["Quality"].(string); ok && (protocol == "opcua" || metric.Name == "opcua") {
		if !strings.Contains(quality, "StatusGood") {
			return nil, ErrIgnored
		}
		delete(metric.Fields, "Quality")
	}
	fields := scalars(metric.Fields)
	values := make(map[string]any, len(fields))
	for name, v := range fields {
		if metric.Name != protocol {
			name = metric.Name + "_" + name
		}
		values[name] = v
	}
	if len(values) == 0 {
		return nil, ErrIgnored
	}
	m := thing.New(thing.KindTelemetry, protocol, "telegraf", device, at, values)
	m.Data.Thing.Name = device
	m.SourceTime = true
	m.ID = thing.StableID("tg", m)
	return []thing.Message{m}, nil
}
