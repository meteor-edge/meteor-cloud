package meteorcloud

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"iter"
	"net/http"
	"net/url"
	"strconv"
	"time"
)

// MaxBatch is the most messages one publish request carries; PublishMany splits larger lists.
const MaxBatch = 500

// timeFormat is RFC 3339 in UTC with milliseconds, as the data plane writes it.
const timeFormat = "2006-01-02T15:04:05.000Z07:00"

func formatTime(t time.Time) string { return t.UTC().Format(timeFormat) }

// Streams publishes, queries and subscribes to one kind of data. A client has
// three: Telemetry, Events and Inference.
type Streams struct {
	c    *Client
	kind string
}

// Kind is "telemetry", "event" or "inference".
func (s *Streams) Kind() string { return s.kind }

type wireMessage struct {
	ID     string          `json:"id"`
	Kind   string          `json:"kind"`
	Stream string          `json:"stream"`
	Data   json.RawMessage `json:"data"`
	Time   string          `json:"time,omitempty"`
	Seq    *int64          `json:"seq,omitempty"`
	Type   string          `json:"type,omitempty"`
}

func encodeData(data any) (json.RawMessage, error) {
	raw, err := json.Marshal(data)
	if err != nil {
		return nil, &Error{Kind: ErrValidation, Code: "invalid_payload", Message: "data is not JSON serialisable: " + err.Error(), Err: err}
	}
	if trimmed := bytes.TrimSpace(raw); len(trimmed) == 0 || trimmed[0] != '{' {
		return nil, newError(ErrValidation, "invalid_payload", "data must encode to a JSON object (a struct or a map)", 0)
	}
	return raw, nil
}

func (s *Streams) wire(stream string, m Message) (wireMessage, error) {
	data, err := encodeData(m.Data)
	if err != nil {
		return wireMessage{}, err
	}
	w := wireMessage{ID: m.ID, Kind: s.kind, Stream: stream, Data: data, Seq: m.Seq, Type: m.Type}
	if w.ID == "" {
		w.ID = newMessageID()
	}
	if !m.Time.IsZero() {
		w.Time = formatTime(m.Time)
	}
	return w, nil
}

// Publish publishes one message and returns once it is durably stored or queued.
// data is anything that encodes to a JSON object. It returns an error of kind
// ErrPublish if the service rejects the message and ErrUnavailable if it could
// not be stored in time; retrying after ErrUnavailable is safe.
func (s *Streams) Publish(ctx context.Context, stream string, data any) (PublishResult, error) {
	return s.PublishMessage(ctx, stream, Message{Data: data})
}

// PublishMessage publishes one message with its own id, time, sequence number or type.
func (s *Streams) PublishMessage(ctx context.Context, stream string, m Message) (PublishResult, error) {
	w, err := s.wire(stream, m)
	if err != nil {
		return PublishResult{}, err
	}
	results, err := s.send(ctx, []wireMessage{w})
	if err != nil {
		return PublishResult{}, err
	}
	r := results[0]
	if !r.OK() {
		msg := r.ErrorMessage
		if msg == "" {
			msg = "The message was rejected"
		}
		return r, newError(ErrPublish, r.ErrorCode, msg, 0)
	}
	return r, nil
}

// PublishMany publishes messages to one stream, MaxBatch per request, and
// returns one result per message in order. Rejected messages do not make it
// fail: check each result's OK. An error means a request failed as a whole;
// the results of the batches sent before it are returned with it.
func (s *Streams) PublishMany(ctx context.Context, stream string, messages []Message) ([]PublishResult, error) {
	wires := make([]wireMessage, len(messages))
	for i, m := range messages {
		w, err := s.wire(stream, m)
		if err != nil {
			return nil, fmt.Errorf("message %d: %w", i, err)
		}
		wires[i] = w
	}
	results := make([]PublishResult, 0, len(wires))
	for start := 0; start < len(wires); start += MaxBatch {
		batch, err := s.send(ctx, wires[start:min(start+MaxBatch, len(wires))])
		if err != nil {
			return results, err
		}
		results = append(results, batch...)
	}
	return results, nil
}

func (s *Streams) send(ctx context.Context, messages []wireMessage) ([]PublishResult, error) {
	if err := s.c.checkOpen(); err != nil {
		return nil, err
	}
	var answer struct {
		Results []struct {
			ID     string `json:"id"`
			Status string `json:"status"`
			Error  *struct {
				Code    string `json:"code"`
				Message string `json:"message"`
			} `json:"error"`
		} `json:"results"`
	}
	if err := s.c.http.request(ctx, http.MethodPost, "/v1/messages", nil, map[string]any{"messages": messages}, &answer); err != nil {
		return nil, err
	}
	if len(answer.Results) != len(messages) {
		return nil, newError(ErrUnavailable, "bad_response",
			fmt.Sprintf("MeteorCloud answered %d results for %d messages", len(answer.Results), len(messages)), 0)
	}
	out := make([]PublishResult, len(messages))
	for i, r := range answer.Results {
		out[i] = PublishResult{ID: r.ID, Status: r.Status}
		if out[i].ID == "" {
			out[i].ID = messages[i].ID
		}
		if r.Error != nil {
			out[i].ErrorCode, out[i].ErrorMessage = r.Error.Code, r.Error.Message
		}
	}
	return out, nil
}

// QueryOptions narrow a query. All fields are optional.
type QueryOptions struct {
	// Start is inclusive, End exclusive.
	Start, End time.Time
	// Limit is the page size, 1 to 1000 (default 100; QueryAll: 500).
	Limit int
	// Order is "asc" (oldest first, the default) or "desc".
	Order string
	// DeviceID and Application keep only one publisher.
	DeviceID, Application string
	// Where keeps events whose data contains these values, e.g. {"severity": "warning"}.
	Where map[string]any
	// Cursor is the NextCursor of the previous page.
	Cursor string
}

func (s *Streams) filters(start, end time.Time, device, app string, where map[string]any) (url.Values, error) {
	q := url.Values{"kind": {s.kind}}
	if !start.IsZero() {
		q.Set("start", formatTime(start))
	}
	if !end.IsZero() {
		q.Set("end", formatTime(end))
	}
	if device != "" {
		q.Set("device_id", device)
	}
	if app != "" {
		q.Set("application", app)
	}
	if len(where) > 0 {
		raw, err := json.Marshal(where)
		if err != nil {
			return nil, &Error{Kind: ErrValidation, Code: "invalid_parameter", Message: "where: " + err.Error(), Err: err}
		}
		q.Set("filter", string(raw))
	}
	return q, nil
}

// Query returns one page of stored messages, oldest first unless Order is "desc".
// Pass page.NextCursor as Cursor for the next page, or use QueryAll.
func (s *Streams) Query(ctx context.Context, stream string, opts QueryOptions) (*Page, error) {
	if err := s.c.checkOpen(); err != nil {
		return nil, err
	}
	q, err := s.filters(opts.Start, opts.End, opts.DeviceID, opts.Application, opts.Where)
	if err != nil {
		return nil, err
	}
	limit := opts.Limit
	if limit == 0 {
		limit = 100
	}
	q.Set("limit", strconv.Itoa(limit))
	order := opts.Order
	if order == "" {
		order = "asc"
	}
	q.Set("order", order)
	if opts.Cursor != "" {
		q.Set("cursor", opts.Cursor)
	}
	var page Page
	if err := s.c.http.request(ctx, http.MethodGet, "/v1/streams/"+url.PathEscape(stream)+"/data", q, nil, &page); err != nil {
		return nil, err
	}
	if page.Events == nil {
		page.Events = []Event{}
	}
	return &page, nil
}

// QueryAll iterates every stored message that matches, fetching page after page
// (opts.Limit per page, default 500). Stop early by breaking out of the loop.
//
//	for ev, err := range c.Telemetry.QueryAll(ctx, "heating.metrics", meteorcloud.QueryOptions{}) {
//		if err != nil { return err }
//		...
//	}
func (s *Streams) QueryAll(ctx context.Context, stream string, opts QueryOptions) iter.Seq2[Event, error] {
	if opts.Limit == 0 {
		opts.Limit = 500
	}
	return func(yield func(Event, error) bool) {
		for {
			page, err := s.Query(ctx, stream, opts)
			if err != nil {
				yield(Event{}, err)
				return
			}
			for _, ev := range page.Events {
				if !yield(ev, nil) {
					return
				}
			}
			if page.NextCursor == "" {
				return
			}
			opts.Cursor = page.NextCursor
		}
	}
}

// AggregateOptions describe an aggregate query.
type AggregateOptions struct {
	// Field is the numeric data field, dots for nesting ("phases.l1"). Not needed for "count".
	Field string
	// Function is "avg" (default), "min", "max", "sum" or "count".
	Function string
	// Bucket is the bucket width such as "30s", "5m", "1h" or "1d" (default "1m").
	Bucket string
	// Start and End bound the window; without Start it is the 24 hours before End (default now).
	Start, End            time.Time
	DeviceID, Application string
	Where                 map[string]any
}

// Aggregate aggregates one numeric field over time buckets.
func (s *Streams) Aggregate(ctx context.Context, stream string, opts AggregateOptions) ([]Bucket, error) {
	if err := s.c.checkOpen(); err != nil {
		return nil, err
	}
	q, err := s.filters(opts.Start, opts.End, opts.DeviceID, opts.Application, opts.Where)
	if err != nil {
		return nil, err
	}
	fn, bucket := opts.Function, opts.Bucket
	if fn == "" {
		fn = "avg"
	}
	if bucket == "" {
		bucket = "1m"
	}
	q.Set("aggregate", fn)
	q.Set("bucket", bucket)
	if opts.Field != "" {
		q.Set("field", opts.Field)
	}
	var answer struct {
		Buckets []Bucket `json:"buckets"`
	}
	if err := s.c.http.request(ctx, http.MethodGet, "/v1/streams/"+url.PathEscape(stream)+"/data", q, nil, &answer); err != nil {
		return nil, err
	}
	if answer.Buckets == nil {
		answer.Buckets = []Bucket{}
	}
	return answer.Buckets, nil
}
