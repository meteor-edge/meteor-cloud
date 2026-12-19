package meteorcloud

import (
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"time"
)

// Event is one stored message: telemetry, an event or an inference result.
type Event struct {
	ID             string          `json:"id"`
	SchemaVersion  int             `json:"schema_version"`
	Kind           string          `json:"kind"`
	Type           string          `json:"type"`
	Stream         string          `json:"stream"`
	OrganizationID string          `json:"organization_id"`
	ApplicationID  string          `json:"application_id"`
	Application    string          `json:"application"`
	DeviceID       string          `json:"device_id"`
	Environment    string          `json:"environment"`
	Time           time.Time       `json:"time"`
	ReceivedAt     time.Time       `json:"received_at"`
	Seq            *int64          `json:"seq,omitempty"`
	Data           json.RawMessage `json:"data"`
}

// Decode unmarshals the event's data into v.
func (e Event) Decode(v any) error { return json.Unmarshal(e.Data, v) }

// Map returns the event's data as a map.
func (e Event) Map() map[string]any {
	var m map[string]any
	_ = json.Unmarshal(e.Data, &m)
	return m
}

// Message is one message to publish with its own id, time, sequence number or type.
// Only Data is required: anything that encodes to a JSON object (a struct or a map).
type Message struct {
	Data any
	// ID makes a publish safe to repeat: a message whose id is already stored is
	// reported "duplicate" and stored nothing. Empty: the SDK generates a UUIDv7.
	ID string
	// Time is when the reading was taken. Zero: when MeteorCloud received it.
	Time time.Time
	Seq  *int64
	Type string
}

// Seq returns a pointer to n, for [Message.Seq].
func Seq(n int64) *int64 { return &n }

// PublishResult is the outcome for one message.
//
// Status is "stored" (durably saved), "accepted" (durably queued: it will be
// stored and processed, but may take a moment to show up in queries),
// "duplicate" (this id was already saved; nothing was written twice) or
// "rejected" (ErrorCode says why).
type PublishResult struct {
	ID           string
	Status       string
	ErrorCode    string
	ErrorMessage string
}

// OK is true for every status except "rejected".
func (r PublishResult) OK() bool {
	return r.Status == "stored" || r.Status == "accepted" || r.Status == "duplicate"
}

// Page is one page of stored events. Pass NextCursor to the next query.
type Page struct {
	Events     []Event `json:"events"`
	NextCursor string  `json:"next_cursor"`
}

// Bucket is one time bucket of an aggregate. Value is nil for an empty bucket.
type Bucket struct {
	Start time.Time `json:"start"`
	Value *float64  `json:"value"`
	Count int64     `json:"count"`
}

// Permissions of an application.
type Permissions struct {
	Publish         []string `json:"publish"`
	Subscribe       []string `json:"subscribe"`
	Read            []string `json:"read"`
	ReceiveCommands bool     `json:"receive_commands"`
	SendCommands    []string `json:"send_commands"`
}

// Identity is who the token says this application is, and what it may do.
type Identity struct {
	OrganizationID string      `json:"organization_id"`
	ApplicationID  string      `json:"application_id"`
	Application    string      `json:"application"`
	Environment    string      `json:"environment"`
	DeviceID       string      `json:"device_id"`
	CredentialID   string      `json:"credential_id"`
	ExpiresAt      time.Time   `json:"expires_at"`
	Permissions    Permissions `json:"permissions"`
}

// Command states. A command ends in SUCCEEDED, FAILED or TIMEOUT.
const (
	StatePending    = "PENDING"
	StateDispatched = "DISPATCHED"
	StateReceived   = "RECEIVED"
	StateExecuting  = "EXECUTING"
	StateSucceeded  = "SUCCEEDED"
	StateFailed     = "FAILED"
	StateTimeout    = "TIMEOUT"
)

// Command is a command sent to an application.
type Command struct {
	ID             string          `json:"id"`
	OrganizationID string          `json:"organization_id"`
	ApplicationID  string          `json:"application_id"`
	Application    string          `json:"application"`
	DeviceID       string          `json:"device_id"`
	Name           string          `json:"name"`
	Payload        json.RawMessage `json:"payload"`
	State          string          `json:"state"`
	IssuedBy       string          `json:"issued_by"`
	IdempotencyKey string          `json:"idempotency_key"`
	Attempts       int             `json:"attempts"`
	MaxAttempts    int             `json:"max_attempts"`
	TimeoutSeconds int             `json:"timeout_seconds"`
	CreatedAt      time.Time       `json:"created_at"`
	UpdatedAt      time.Time       `json:"updated_at"`
	ExpiresAt      time.Time       `json:"expires_at"`
	CompletedAt    *time.Time      `json:"completed_at,omitempty"`
	Result         json.RawMessage `json:"result,omitempty"`
	Error          string          `json:"error,omitempty"`
}

// Done is true once the command is SUCCEEDED, FAILED or TIMEOUT.
func (c *Command) Done() bool {
	return c.State == StateSucceeded || c.State == StateFailed || c.State == StateTimeout
}

// Succeeded is true for a SUCCEEDED command.
func (c *Command) Succeeded() bool { return c.State == StateSucceeded }

// Decode unmarshals the command's payload into v.
func (c *Command) Decode(v any) error {
	if len(c.Payload) == 0 {
		return json.Unmarshal([]byte("{}"), v)
	}
	return json.Unmarshal(c.Payload, v)
}

// newMessageID returns a UUIDv7 (RFC 9562): time ordered, like the ids the data plane generates.
func newMessageID() string {
	var b [16]byte
	binary.BigEndian.PutUint64(b[:8], uint64(time.Now().UnixMilli())<<16)
	_, _ = rand.Read(b[6:])
	b[6] = 0x70 | b[6]&0x0f
	b[8] = 0x80 | b[8]&0x3f
	return formatUUID(b)
}

// newKey returns a random hex key (idempotency keys, subscription ids).
func newKey() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

func formatUUID(b [16]byte) string {
	s := hex.EncodeToString(b[:])
	return s[0:8] + "-" + s[8:12] + "-" + s[12:16] + "-" + s[16:20] + "-" + s[20:]
}
