// Package state holds the engine's durable records (evaluation state, device cursors,
// timers and the action outbox) and the Store interface that persists them.
//
// Every record that changes the outcome of a rule is written before the triggering
// event is acknowledged, so a restarted worker resumes exactly where the last commit
// left off. Concurrency between workers is optimistic: each record carries a version
// and a commit fails with ErrConflict when someone else wrote it first.
package state

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"slices"
	"time"

	"meteorcloud/dataplane/internal/rules/eval"
)

// ErrConflict means a record changed since it was loaded. Reload and re-evaluate.
var ErrConflict = errors.New("rule state changed concurrently")

// Alert phases kept by the engine. Acknowledged and silenced are control-plane
// overlays on an alert record, not engine phases.
const (
	PhaseNormal   = "normal"
	PhasePending  = "pending"
	PhaseFiring   = "firing"
	PhaseCooldown = "cooldown"
)

// Key addresses one rule on one device.
type Key struct {
	RuleID   string
	DeviceID string
}

// RuleState is the evaluation state of one rule for one device.
type RuleState struct {
	RuleID        string             `json:"rule_id"`
	DeviceID      string             `json:"device_id"`
	OrgID         string             `json:"organization_id"`
	RuleVersion   int                `json:"rule_version"`
	ConditionHash string             `json:"condition_hash"`
	Phase         string             `json:"phase"`
	PhaseSince    time.Time          `json:"phase_since"`
	Episode       int64              `json:"episode"`
	ActiveAlerts  int                `json:"active_alerts,omitempty"`
	CooldownUntil time.Time          `json:"cooldown_until,omitempty"`
	ActivatedAt   time.Time          `json:"activated_at"`
	LastEvaluated time.Time          `json:"last_evaluated"`
	LastEventID   string             `json:"last_event_id,omitempty"`
	LastValues    map[string]float64 `json:"last_values,omitempty"`
	Nodes         eval.State         `json:"nodes"`
	// WarmUntil holds a rule on combined devices back until all of them have reported, or
	// this time; only values from after WarmFrom count for that. MemberSource is the
	// Member.Source it reads, Combine its Scope.Combine. Empty for other rules.
	WarmUntil    time.Time `json:"warm_until,omitzero"`
	WarmFrom     time.Time `json:"warm_from,omitzero"`
	MemberSource string    `json:"member_source,omitempty"`
	Combine      string    `json:"combine,omitempty"`
	// TimerDue is the due time currently stored for this rule and device (zero: none).
	TimerDue time.Time `json:"timer_due,omitempty"`
	// Version is the optimistic-lock version: 0 for a record never stored.
	Version int64 `json:"version"`
}

// Retired reports whether the record is a tombstone: the rule or device is out of the
// picture and only the episode counter still matters.
func (s *RuleState) Retired() bool { return s.ConditionHash == "" }

// Retire turns the record into a tombstone, keeping the episode counter.
func (s *RuleState) Retire(now time.Time) {
	s.ConditionHash, s.Nodes = "", eval.State{}
	s.Phase, s.PhaseSince, s.ActiveAlerts = PhaseNormal, now, 0
	s.CooldownUntil, s.TimerDue, s.LastValues = time.Time{}, time.Time{}, nil
}

func (s *RuleState) Key() Key { return Key{s.RuleID, s.DeviceID} }

// Clone deep-copies a state.
func (s *RuleState) Clone() *RuleState {
	c := *s
	c.LastValues = maps.Clone(s.LastValues)
	c.Nodes = make(eval.State, len(s.Nodes))
	for path, ns := range s.Nodes {
		n := *ns
		if ns.Last != nil {
			last := *ns.Last
			n.Last = &last
		}
		if ns.Since != nil {
			since := *ns.Since
			n.Since = &since
		}
		n.Buckets = slices.Clone(ns.Buckets)
		c.Nodes[path] = &n
	}
	return &c
}

// RecentIDs is how many event ids per device are kept for duplicate detection.
const RecentIDs = 64

// Cursor is per-device progress shared by every rule: the event-time watermark and
// the most recent event ids, for out-of-order and duplicate handling. Watermark and
// Recent are the device's own events; each application on the device has its own
// in Apps, so a busy app or one with another clock never makes the agent's metrics
// late or pushes their ids out of the duplicate window (and the other way round).
type Cursor struct {
	DeviceID  string                   `json:"device_id"`
	OrgID     string                   `json:"organization_id"`
	Watermark time.Time                `json:"watermark"`
	LastSeen  time.Time                `json:"last_seen"`
	Recent    []string                 `json:"recent"`
	Apps      map[string]*SourceCursor `json:"apps,omitempty"`
	Version   int64                    `json:"version"`
}

// SourceCursor is one application's progress on the device. Streams holds the
// newest event time per stream, so a rule is late only against the streams it
// reads (an app's busy debug stream never makes its readings look late).
type SourceCursor struct {
	Watermark time.Time            `json:"watermark"`
	LastSeen  time.Time            `json:"last_seen"`
	Recent    []string             `json:"recent"`
	Streams   map[string]time.Time `json:"streams,omitempty"`
}

// MaxApps bounds the applications tracked per device; past it the one heard from
// least recently is forgotten (its next event starts it over). MaxStreams bounds
// the streams tracked per application the same way.
const (
	MaxApps    = 32
	MaxStreams = 32
)

// SeenFrom reports whether an event id was already processed for the source
// (app "" is the device itself).
func (c *Cursor) SeenFrom(app, id string) bool {
	if app == "" {
		return c.Seen(id)
	}
	s := c.Apps[app]
	return s != nil && slices.Contains(s.Recent, id)
}

// WatermarkOf is the newest event time of the source (app "" is the device).
func (c *Cursor) WatermarkOf(app string) time.Time {
	if app == "" {
		return c.Watermark
	}
	if s := c.Apps[app]; s != nil {
		return s.Watermark
	}
	return time.Time{}
}

// AppStreamWatermark is the newest event time on an application stream: from
// that application, or from any application on the device when app is "".
func (c *Cursor) AppStreamWatermark(app, stream string) time.Time {
	if app != "" {
		if s := c.Apps[app]; s != nil {
			return s.Streams[stream]
		}
		return time.Time{}
	}
	var out time.Time
	for _, s := range c.Apps {
		if t := s.Streams[stream]; t.After(out) {
			out = t
		}
	}
	return out
}

// Record notes a processed event of the source on stream at event time t, seen at wall.
func (c *Cursor) Record(app, stream, id string, t, wall time.Time) {
	c.LastSeen = wall
	if app == "" {
		c.Remember(id)
		if t.After(c.Watermark) {
			c.Watermark = t
		}
		return
	}
	s := c.Apps[app]
	if s == nil {
		if c.Apps == nil {
			c.Apps = map[string]*SourceCursor{}
		}
		if len(c.Apps) >= MaxApps {
			oldest := ""
			for k, v := range c.Apps {
				if oldest == "" || v.LastSeen.Before(c.Apps[oldest].LastSeen) {
					oldest = k
				}
			}
			delete(c.Apps, oldest)
		}
		s = &SourceCursor{}
		c.Apps[app] = s
	}
	s.LastSeen = wall
	s.Recent = appendRecent(s.Recent, id)
	if t.After(s.Watermark) {
		s.Watermark = t
	}
	if _, ok := s.Streams[stream]; !ok {
		if s.Streams == nil {
			s.Streams = map[string]time.Time{}
		}
		if len(s.Streams) >= MaxStreams {
			oldest := ""
			for k, v := range s.Streams {
				if oldest == "" || v.Before(s.Streams[oldest]) {
					oldest = k
				}
			}
			delete(s.Streams, oldest)
		}
	}
	if old, ok := s.Streams[stream]; !ok || t.After(old) {
		s.Streams[stream] = t
	}
}

func appendRecent(list []string, id string) []string {
	list = append(list, id)
	if len(list) > RecentIDs {
		list = append([]string(nil), list[len(list)-RecentIDs:]...)
	}
	return list
}

// Seen reports whether an event id was already processed.
func (c *Cursor) Seen(id string) bool {
	for _, r := range c.Recent {
		if r == id {
			return true
		}
	}
	return false
}

// Remember records an event id, keeping the last RecentIDs.
func (c *Cursor) Remember(id string) { c.Recent = appendRecent(c.Recent, id) }

// Timer asks for a re-evaluation of one rule on one device at Due.
type Timer struct {
	RuleID   string    `json:"rule_id"`
	DeviceID string    `json:"device_id"`
	OrgID    string    `json:"organization_id"`
	Due      time.Time `json:"due"`
}

// Member is the latest value of one field on one device, kept for a rule that watches its
// devices as one.
type Member struct {
	RuleID string
	// Source stands for the application, streams and fields the rule read when this was
	// stored: a worker that still has an older version must not mix its values in.
	Source   string
	DeviceID string
	OrgID    string
	Field    string
	Value    float64
	At       time.Time
}

// MemberClear removes the members of a rule that are older than Before (zero: all).
type MemberClear struct {
	RuleID string
	Before time.Time
}

// Outbox statuses.
const (
	OutboxPending   = "pending"
	OutboxDelivered = "delivered"
	OutboxDead      = "dead"
)

// OutboxItem is one action to perform, committed together with the state change
// that produced it. Key is unique: a replayed transition cannot enqueue twice.
type OutboxItem struct {
	ID          int64           `json:"id"`
	Key         string          `json:"idempotency_key"`
	OrgID       string          `json:"organization_id"`
	RuleID      string          `json:"rule_id"`
	RuleVersion int             `json:"rule_version"`
	DeviceID    string          `json:"device_id"`
	Transition  string          `json:"transition"`
	ActionType  string          `json:"action_type"`
	Target      string          `json:"target,omitempty"` // what the action is sent to; order is kept per target
	Payload     json.RawMessage `json:"payload"`
	Status      string          `json:"status"`
	Attempts    int             `json:"attempts"`
	NextAttempt time.Time       `json:"next_attempt_at"`
	LastError   string          `json:"last_error,omitempty"`
	CreatedAt   time.Time       `json:"created_at"`
}

// Batch is everything one evaluation changes, committed atomically.
type Batch struct {
	Cursor      *Cursor
	States      []*RuleState // inserted (Version 0) or updated (compare-and-swap)
	Deleted     []*RuleState // removed (compare-and-swap)
	TimersSet   []Timer
	TimersClear []Key
	Outbox      []OutboxItem
	// Members replace older values only; MembersClear runs first.
	Members      []Member
	MembersClear []MemberClear
}

// Empty reports whether the batch writes nothing.
func (b *Batch) Empty() bool {
	return b.Cursor == nil && len(b.States) == 0 && len(b.Deleted) == 0 &&
		len(b.TimersSet) == 0 && len(b.TimersClear) == 0 && len(b.Outbox) == 0 &&
		len(b.Members) == 0 && len(b.MembersClear) == 0
}

// Store persists engine records.
type Store interface {
	// LoadCursor returns the device cursor, or nil when the device is new.
	LoadCursor(ctx context.Context, deviceID string) (*Cursor, error)
	// LoadStates returns the stored states of the given rules for a device; missing
	// rules are absent from the map.
	LoadStates(ctx context.Context, deviceID string, ruleIDs []string) (map[string]*RuleState, error)
	// CommitMany commits each batch atomically and independently (group commit): the
	// error at index i belongs to batch i only. On success the versions inside each
	// batch are advanced to the stored values.
	CommitMany(ctx context.Context, batches []*Batch) []error
	// ClaimTimers returns up to limit timers due at or before now and pushes their due
	// time forward by lease, so another worker does not claim them meanwhile. A timer
	// that is not cleared or rescheduled fires again after the lease.
	ClaimTimers(ctx context.Context, now time.Time, lease time.Duration, limit int) ([]Timer, error)
	// StatesForRule pages through the states of one rule (status API, reconciling a
	// changed or removed rule). Pass the last device id seen as after.
	StatesForRule(ctx context.Context, ruleID, after string, limit int) ([]*RuleState, error)
	// LoadMembers returns the values kept for a rule on combined devices and this source.
	LoadMembers(ctx context.Context, ruleID, source string) ([]Member, error)
	// RuleIDs lists every rule that has stored state, tombstones excluded.
	RuleIDs(ctx context.Context) ([]string, error)
	// Counts returns the number of stored timers and pending outbox items.
	Counts(ctx context.Context) (timers, outbox int, err error)
	Ping(ctx context.Context) error
	Close()
}
