// Package thing is the common message format (meteor.thing/v1) every protocol
// is mapped to before it leaves the device. A thing message is the data of an
// ordinary data API message (contracts/data-plane-v1.md, "Thing messages"), so
// a new protocol never needs a cloud change.
package thing

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// Schema is the value of data.schema.
const Schema = "meteor.thing/v1"

// Kinds a thing message may have. Commands come later (reserved).
const (
	KindTelemetry = "telemetry"
	KindEvent     = "event"
)

// Thing says which sensor or machine behind the gateway a message is about.
// Key is "<protocol>:<native id>" and is unique on this gateway; Zigbee and
// LoRaWAN keys (EUI-64) are unique worldwide.
type Thing struct {
	Key      string `json:"key"`
	Protocol string `json:"protocol"`
	Source   string `json:"source"`
	Name     string `json:"name,omitempty"`
	Model    string `json:"model,omitempty"`
}

// Data is the payload of a thing message.
type Data struct {
	Schema  string            `json:"schema"`
	Thing   Thing             `json:"thing"`
	Type    string            `json:"type,omitempty"`
	Values  map[string]any    `json:"values"`
	Units   map[string]string `json:"units,omitempty"`
	Quality string            `json:"quality,omitempty"`
	Link    map[string]any    `json:"link,omitempty"`
	Raw     json.RawMessage   `json:"raw,omitempty"`
}

// Message is one data API message (POST /v1/messages) with thing data.
type Message struct {
	ID     string    `json:"id"`
	Kind   string    `json:"kind"`
	Type   string    `json:"type,omitempty"`
	Stream string    `json:"stream"`
	Time   time.Time `json:"time"`
	Data   Data      `json:"data"`
	// SourceTime says Time came from the source, not from when the bridge got it.
	// Messages without it go through the redelivery filter. Not sent.
	SourceTime bool `json:"-"`
}

// MaxDataBytes keeps a message under the data API's 64 KB limit with room for the envelope.
const MaxDataBytes = 60 * 1024

var (
	protocolRE = regexp.MustCompile(`^[a-z][a-z0-9-]{0,30}$`)
	notSegment = regexp.MustCompile(`[^a-z0-9_-]+`)
	segmentRE  = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]*$`)
	// hashTail is what Segment adds to an id it changed. An id that already ends
	// like that is changed too, so a kept id never equals a changed one.
	hashTail = regexp.MustCompile(`-[0-9a-f]{8}$`)
)

// Segment turns a native id into a stream segment. An id that already is a
// valid segment (lowercase letters, digits, "_" and "-") is used as it is,
// unless it ends in "-" and 8 hex digits, the form of a changed one.
// Any other id is lowercased, other characters become "-", and a short hash of
// the exact id is added, so "Tank A" and "Tank.A" never share a stream. At
// most 62 characters.
func Segment(id string) string {
	if len(id) <= 62 && segmentRE.MatchString(id) && !hashTail.MatchString(id) {
		return id
	}
	s := notSegment.ReplaceAllString(strings.ToLower(id), "-")
	s = strings.Trim(s, "-_")
	if len(s) > 53 {
		s = strings.TrimRight(s[:53], "-_")
	}
	sum := sha256.Sum256([]byte(id))
	if s == "" {
		return "x-" + hex.EncodeToString(sum[:4])
	}
	return s + "-" + hex.EncodeToString(sum[:4])
}

// Stream is the stream of one thing: things.<protocol>.<id segment>.
func Stream(protocol, nativeID string) string {
	return "things." + protocol + "." + Segment(nativeID)
}

// New builds a telemetry or event message for a thing. The id is filled in by StableID.
func New(kind, protocol, source, nativeID string, at time.Time, values map[string]any) Message {
	if values == nil {
		values = map[string]any{}
	}
	return Message{
		Kind:   kind,
		Stream: Stream(protocol, nativeID),
		Time:   at.UTC(),
		Data: Data{
			Schema: Schema,
			Thing:  Thing{Key: protocol + ":" + nativeID, Protocol: protocol, Source: source},
			Values: values,
		},
	}
}

// StableID is the message id from the thing, the time and the values, so the
// same reading always gets the same id and a retry is a duplicate in the cloud.
// prefix is a short profile tag (letters and digits).
func StableID(prefix string, m Message) string {
	values, _ := json.Marshal(m.Data.Values) // map keys are sorted: canonical
	h := sha256.New()
	fmt.Fprintf(h, "%s|%s|%s|%s|", m.Data.Thing.Key, m.Kind, m.Data.Type, m.Time.UTC().Format(time.RFC3339Nano))
	h.Write(values)
	return prefix + "-" + hex.EncodeToString(h.Sum(nil))[:40]
}

// ValidProtocol says whether p can be a thing's protocol (and a stream segment).
func ValidProtocol(p string) bool { return protocolRE.MatchString(p) }

// ForDevice scopes an id to one gateway device: ids are unique per
// organization, and two gateways can report a thing of the same name.
func ForDevice(deviceID, id string) string {
	prefix, _, _ := strings.Cut(id, "-")
	sum := sha256.Sum256([]byte(deviceID + "|" + id))
	return prefix + "-" + hex.EncodeToString(sum[:20])
}

// Validate checks what the data API would refuse, before the message is spooled.
func (m *Message) Validate() error {
	if m.Kind != KindTelemetry && m.Kind != KindEvent {
		return fmt.Errorf("kind %q is not telemetry or event", m.Kind)
	}
	if !protocolRE.MatchString(m.Data.Thing.Protocol) {
		return fmt.Errorf("protocol %q is not a short lowercase name", m.Data.Thing.Protocol)
	}
	if m.Data.Thing.Key == "" || m.ID == "" || m.Stream == "" {
		return errors.New("message without thing key, id or stream")
	}
	if m.Time.IsZero() {
		return errors.New("message without time")
	}
	b, err := json.Marshal(m.Data)
	if err != nil {
		return fmt.Errorf("data is not JSON: %w", err)
	}
	if len(b) > MaxDataBytes {
		return fmt.Errorf("data is %d bytes, more than %d", len(b), MaxDataBytes)
	}
	return nil
}
