package profile

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"strconv"
	"strings"

	"meteorcloud/bridge/internal/thing"
)

// generic-json maps any source that publishes JSON, described by a mapping file
// (BRIDGE_GENERIC_JSON_FILE) instead of code:
//
//	[{"filter": "sensors/+/state", "protocol": "wifi", "source": "esp32",
//	  "thing_id": "topic:1", "values": "data", "time": "ts", "time_format": "unix_ms",
//	  "kind": "telemetry", "name": "name"}]
//
// thing_id is "topic:<level>" (0-based) or a JSON path; values is a JSON path
// to an object ("" or "." is the whole payload); time and name are optional paths.
type genericJSON struct {
	mappings []Mapping
}

// Mapping describes one topic filter of a generic-json source.
type Mapping struct {
	Filter     string `json:"filter"`
	Protocol   string `json:"protocol"`
	Source     string `json:"source"`
	ThingID    string `json:"thing_id"`
	Values     string `json:"values"`
	Time       string `json:"time"`
	TimeFormat string `json:"time_format"`
	Kind       string `json:"kind"`
	Type       string `json:"type"`
	Name       string `json:"name"`
}

func init() {
	Register("generic-json", func(s Settings) (Profile, error) {
		raw := s.Get("MAPPINGS", "")
		if path := s.Get("FILE", ""); path != "" {
			b, err := os.ReadFile(path)
			if err != nil {
				return nil, fmt.Errorf("generic-json mappings: %w", err)
			}
			raw = string(b)
		}
		if raw == "" {
			return nil, fmt.Errorf("generic-json needs BRIDGE_GENERIC_JSON_FILE or BRIDGE_GENERIC_JSON_MAPPINGS")
		}
		return NewGenericJSON([]byte(raw))
	})
}

// NewGenericJSON builds the profile from a JSON list of mappings.
func NewGenericJSON(raw []byte) (Profile, error) {
	var ms []Mapping
	if err := json.Unmarshal(raw, &ms); err != nil {
		return nil, fmt.Errorf("generic-json mappings are not a JSON list: %w", err)
	}
	for i := range ms {
		m := &ms[i]
		if m.Filter == "" || m.Protocol == "" || m.ThingID == "" {
			return nil, fmt.Errorf("mapping %d needs filter, protocol and thing_id", i)
		}
		if !thing.ValidProtocol(m.Protocol) {
			return nil, fmt.Errorf("mapping %d: protocol %q must be a short lowercase name, for example wifi", i, m.Protocol)
		}
		if err := ValidFilter(m.Filter); err != nil {
			return nil, fmt.Errorf("mapping %d: %w", i, err)
		}
		if m.Source == "" {
			m.Source = "generic-json"
		}
		if m.Kind == "" {
			m.Kind = thing.KindTelemetry
		}
		if m.Kind != thing.KindTelemetry && m.Kind != thing.KindEvent {
			return nil, fmt.Errorf("mapping %d: kind must be telemetry or event", i)
		}
	}
	return &genericJSON{mappings: ms}, nil
}

func (*genericJSON) Name() string { return "generic-json" }

func (g *genericJSON) Filters() []string {
	out := make([]string, 0, len(g.mappings))
	for _, m := range g.mappings {
		out = append(out, m.Filter)
	}
	return out
}

func (g *genericJSON) Map(in Input) ([]thing.Message, error) {
	for _, m := range g.mappings {
		if Match(m.Filter, in.Topic) {
			return m.apply(in)
		}
	}
	return nil, ErrIgnored
}

func (m Mapping) apply(in Input) ([]thing.Message, error) {
	var doc any
	if err := json.Unmarshal(in.Payload, &doc); err != nil {
		return nil, fmt.Errorf("payload is not JSON: %w", err)
	}
	id, err := m.thingID(in.Topic, in.Payload)
	if err != nil {
		return nil, err
	}
	raw, ok := lookup(doc, m.Values)
	obj, isObj := raw.(map[string]any)
	if !ok || !isObj {
		return nil, fmt.Errorf("values path %q is not an object", m.Values)
	}
	values := scalars(obj)
	if len(values) == 0 {
		return nil, ErrIgnored
	}
	at, sourceTime := in.Received, false
	if m.Time != "" {
		if v, ok := lookup(doc, m.Time); ok {
			t, ok := parseTime(v, m.TimeFormat)
			if !ok {
				return nil, fmt.Errorf("time %v is not %s", v, m.TimeFormat)
			}
			at, sourceTime = t, true
		}
	}
	msg := thing.New(m.Kind, m.Protocol, m.Source, id, at, values)
	if m.Type != "" {
		msg.Type, msg.Data.Type = m.Type, m.Type
	}
	if m.Name != "" {
		if v, ok := lookup(doc, m.Name); ok {
			if s, ok := v.(string); ok {
				msg.Data.Thing.Name = s
			}
		}
	}
	msg.SourceTime = sourceTime
	msg.ID = thing.StableID("gj", msg)
	return []thing.Message{msg}, nil
}

func (m Mapping) thingID(topic string, payload []byte) (string, error) {
	if level, ok := strings.CutPrefix(m.ThingID, "topic:"); ok {
		n, err := strconv.Atoi(level)
		parts := strings.Split(topic, "/")
		if err != nil || n < 0 || n >= len(parts) || parts[n] == "" {
			return "", fmt.Errorf("thing_id %q: topic %q has no such level", m.ThingID, topic)
		}
		return parts[n], nil
	}
	// Numbers as written: a float64 would merge ids above 2^53.
	var doc any
	dec := json.NewDecoder(bytes.NewReader(payload))
	dec.UseNumber()
	if err := dec.Decode(&doc); err != nil {
		return "", fmt.Errorf("payload is not JSON: %w", err)
	}
	v, ok := lookup(doc, m.ThingID)
	if !ok {
		return "", fmt.Errorf("thing_id path %q not in payload", m.ThingID)
	}
	switch x := v.(type) {
	case string:
		if x != "" {
			return x, nil
		}
	case json.Number:
		return x.String(), nil
	}
	return "", fmt.Errorf("thing_id path %q is not a string or number", m.ThingID)
}
