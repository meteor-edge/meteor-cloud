package meteorcloud

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

// fake is a scripted data plane: handler answers, and every request is recorded.
type fake struct {
	t        *testing.T
	mu       sync.Mutex
	requests []*recorded
	handler  func(w http.ResponseWriter, r *http.Request, n int)
	srv      *httptest.Server
}

type recorded struct {
	method, path, query, auth, ua string
	body                          map[string]any
	at                            time.Time
}

func newFake(t *testing.T, h func(w http.ResponseWriter, r *http.Request, n int)) *fake {
	f := &fake{t: t, handler: h}
	f.srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		rec := &recorded{method: r.Method, path: r.URL.Path, query: r.URL.RawQuery, auth: r.Header.Get("Authorization"),
			ua: r.Header.Get("User-Agent"), at: time.Now()}
		_ = json.Unmarshal(raw, &rec.body)
		f.mu.Lock()
		f.requests = append(f.requests, rec)
		n := len(f.requests)
		f.mu.Unlock()
		r.Body = io.NopCloser(strings.NewReader(string(raw)))
		h(w, r, n)
	}))
	t.Cleanup(f.srv.Close)
	return f
}

func (f *fake) recorded() []*recorded {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]*recorded(nil), f.requests...)
}

func (f *fake) client(t *testing.T, mod func(*Config)) *Client {
	cfg := Config{Endpoint: f.srv.URL, Token: "mca_test", RetryTime: 5 * time.Second, Timeout: 2 * time.Second}
	if mod != nil {
		mod(&cfg)
	}
	c, err := New(cfg, WithLogger(slog.New(slog.NewTextHandler(io.Discard, nil))))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.Close() })
	return c
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func errBody(code string) map[string]any {
	return map[string]any{"error": map[string]any{"code": code, "message": "because " + code}}
}

func publishAnswer(r *http.Request, status string) map[string]any {
	var body struct {
		Messages []map[string]any `json:"messages"`
	}
	_ = json.NewDecoder(r.Body).Decode(&body)
	var results []any
	for i, m := range body.Messages {
		res := map[string]any{"index": i, "id": m["id"], "status": status}
		if status == "rejected" {
			res["error"] = map[string]any{"code": "forbidden_stream", "message": "no"}
		}
		results = append(results, res)
	}
	return map[string]any{"results": results}
}

func messageIDs(r *recorded) []string {
	var ids []string
	msgs, _ := r.body["messages"].([]any)
	for _, m := range msgs {
		ids = append(ids, m.(map[string]any)["id"].(string))
	}
	return ids
}

func TestPublishSendsMessage(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 200, publishAnswer(r, "stored")) })
	c := f.client(t, nil)
	at := time.Date(2026, 12, 19, 10, 0, 0, 0, time.UTC)
	res, err := c.Events.PublishMessage(context.Background(), "heating.events",
		Message{Data: struct {
			Type string `json:"type"`
		}{"compressor_start"}, Time: at, Seq: Seq(3), Type: "compressor_start"})
	if err != nil || res.Status != "stored" || !res.OK() {
		t.Fatalf("got %+v %v", res, err)
	}
	req := f.recorded()[0]
	if req.auth != "Bearer mca_test" || !strings.HasPrefix(req.ua, "meteorcloud-go/") {
		t.Fatalf("headers %q %q", req.auth, req.ua)
	}
	m := req.body["messages"].([]any)[0].(map[string]any)
	if m["kind"] != "event" || m["stream"] != "heating.events" || m["time"] != "2026-12-19T10:00:00.000Z" ||
		m["seq"] != float64(3) || m["type"] != "compressor_start" || m["data"].(map[string]any)["type"] != "compressor_start" {
		t.Fatalf("message %v", m)
	}
	if m["id"] != res.ID {
		t.Fatal("result id must be the generated id")
	}
}

func TestPublishRefusesNonObjects(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 200, publishAnswer(r, "stored")) })
	c := f.client(t, nil)
	for _, data := range []any{nil, []int{1}, "x", 3, func() {}} {
		if _, err := c.Telemetry.Publish(context.Background(), "s", data); !errors.Is(err, ErrValidation) {
			t.Errorf("%T: want ErrValidation, got %v", data, err)
		}
	}
	if len(f.recorded()) != 0 {
		t.Fatal("nothing may be sent")
	}
}

func TestPublishRejected(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 200, publishAnswer(r, "rejected")) })
	c := f.client(t, nil)
	_, err := c.Telemetry.Publish(context.Background(), "s", map[string]any{"a": 1})
	var e *Error
	if !errors.Is(err, ErrPublish) || !errors.As(err, &e) || e.Code != "forbidden_stream" {
		t.Fatalf("got %v", err)
	}
	results, err := c.Telemetry.PublishMany(context.Background(), "s", []Message{{Data: map[string]any{}}, {Data: map[string]any{}}})
	if err != nil || len(results) != 2 || results[0].OK() || results[1].ErrorCode != "forbidden_stream" {
		t.Fatalf("publish many: %+v %v", results, err)
	}
}

func TestPublishManyBatches(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 200, publishAnswer(r, "accepted")) })
	c := f.client(t, nil)
	msgs := make([]Message, 1201)
	for i := range msgs {
		msgs[i] = Message{Data: map[string]int{"i": i}}
	}
	results, err := c.Telemetry.PublishMany(context.Background(), "s", msgs)
	if err != nil || len(results) != 1201 {
		t.Fatalf("%d results, %v", len(results), err)
	}
	var sizes []int
	for _, r := range f.recorded() {
		sizes = append(sizes, len(messageIDs(r)))
	}
	if len(sizes) != 3 || sizes[0] != 500 || sizes[1] != 500 || sizes[2] != 201 {
		t.Fatalf("batches %v", sizes)
	}
}

func TestRetryKeepsIDsAndHonoursRetryAfter(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, n int) {
		switch n {
		case 1:
			w.Header().Set("Retry-After", "1")
			writeJSON(w, 503, errBody("overloaded"))
		case 2:
			writeJSON(w, 502, errBody("bad_gateway"))
		default:
			writeJSON(w, 200, publishAnswer(r, "duplicate"))
		}
	})
	c := f.client(t, nil)
	start := time.Now()
	res, err := c.Telemetry.Publish(context.Background(), "s", map[string]any{"a": 1})
	if err != nil || res.Status != "duplicate" {
		t.Fatalf("got %+v %v", res, err)
	}
	reqs := f.recorded()
	if len(reqs) != 3 {
		t.Fatalf("%d requests", len(reqs))
	}
	if gap := reqs[1].at.Sub(reqs[0].at); gap < 900*time.Millisecond {
		t.Fatalf("Retry-After not honoured: %s", gap)
	}
	if messageIDs(reqs[0])[0] != messageIDs(reqs[2])[0] {
		t.Fatal("retries must carry the same id")
	}
	if time.Since(start) > 4*time.Second {
		t.Fatal("too slow")
	}
}

func TestRetryStopsAtBudget(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) {
		w.Header().Set("Retry-After", "120")
		writeJSON(w, 503, errBody("overloaded"))
	})
	c := f.client(t, func(c *Config) { c.RetryTime = 3 * time.Second })
	start := time.Now()
	_, err := c.Telemetry.Publish(context.Background(), "s", map[string]any{})
	if !errors.Is(err, ErrUnavailable) || time.Since(start) > time.Second || len(f.recorded()) != 1 {
		t.Fatalf("a Retry-After beyond the budget fails at once: %v after %s, %d requests", err, time.Since(start), len(f.recorded()))
	}
}

func TestNetworkErrorsAreRetried(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, n int) {
		if n == 1 {
			conn, _, _ := w.(http.Hijacker).Hijack()
			conn.Close()
			return
		}
		writeJSON(w, 200, publishAnswer(r, "stored"))
	})
	c := f.client(t, nil)
	if _, err := c.Telemetry.Publish(context.Background(), "s", map[string]any{}); err != nil {
		t.Fatal(err)
	}
	reqs := f.recorded()
	if len(reqs) != 2 || messageIDs(reqs[0])[0] != messageIDs(reqs[1])[0] {
		t.Fatalf("%d requests", len(reqs))
	}
}

func TestErrorClassesAndNoRetry(t *testing.T) {
	for status, kind := range map[int]error{400: ErrValidation, 401: ErrAuthentication, 403: ErrPermission, 404: ErrNotFound,
		413: ErrValidation, 500: ErrUnavailable} {
		f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, status, errBody("code_x")) })
		c := f.client(t, func(c *Config) { c.RetryTime = time.Second })
		_, err := c.Whoami(context.Background())
		var e *Error
		if !errors.Is(err, kind) || !errors.As(err, &e) || e.Code != "code_x" || e.Status != status {
			t.Errorf("%d: got %v", status, err)
		}
		if status != 401 && len(f.recorded()) != 1 {
			t.Errorf("%d: %d requests, want no retry", status, len(f.recorded()))
		}
	}
}

func TestRateLimitedAfterBudget(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 429, errBody("rate_limited")) })
	c := f.client(t, func(c *Config) { c.RetryTime = 800 * time.Millisecond })
	if _, err := c.Whoami(context.Background()); !errors.Is(err, ErrRateLimited) || len(f.recorded()) < 2 {
		t.Fatalf("got %v after %d requests", err, len(f.recorded()))
	}
}

func TestContextCancelStopsRetries(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 503, errBody("overloaded")) })
	c := f.client(t, func(c *Config) { c.RetryTime = time.Minute })
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, err := c.Whoami(ctx)
	if !errors.Is(err, context.DeadlineExceeded) || time.Since(start) > 2*time.Second {
		t.Fatalf("got %v after %s", err, time.Since(start))
	}
}

func TestQueryAndQueryAll(t *testing.T) {
	ev := func(id string, power int) map[string]any {
		return map[string]any{"id": id, "stream": "energy.metrics", "kind": "telemetry", "time": "2026-12-19T10:00:00Z",
			"device_id": "dev-1", "seq": 4, "data": map[string]any{"power": power}}
	}
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) {
		if r.URL.Query().Get("cursor") == "" {
			writeJSON(w, 200, map[string]any{"events": []any{ev("a", 1), ev("b", 2)}, "next_cursor": "c2"})
			return
		}
		writeJSON(w, 200, map[string]any{"events": []any{ev("c", 3)}, "next_cursor": nil})
	})
	c := f.client(t, nil)
	ctx := context.Background()
	page, err := c.Telemetry.Query(ctx, "energy.metrics", QueryOptions{Limit: 2, Order: "desc", DeviceID: "dev-1",
		Start: time.Date(2026, 12, 19, 9, 0, 0, 0, time.UTC), Where: map[string]any{"phase": "l1"}})
	if err != nil || len(page.Events) != 2 || page.NextCursor != "c2" {
		t.Fatalf("page %+v %v", page, err)
	}
	var data struct{ Power int }
	if err := page.Events[1].Decode(&data); err != nil || data.Power != 2 || *page.Events[0].Seq != 4 || page.Events[0].DeviceID != "dev-1" {
		t.Fatalf("event %+v", page.Events[1])
	}
	q := f.recorded()[0].query
	for _, want := range []string{"kind=telemetry", "limit=2", "order=desc", "device_id=dev-1",
		"start=2026-12-19T09%3A00%3A00.000Z", "filter=%7B%22phase%22%3A%22l1%22%7D"} {
		if !strings.Contains(q, want) {
			t.Errorf("query %q lacks %s", q, want)
		}
	}
	var ids []string
	for e, err := range c.Telemetry.QueryAll(ctx, "energy.metrics", QueryOptions{}) {
		if err != nil {
			t.Fatal(err)
		}
		ids = append(ids, e.ID)
	}
	if strings.Join(ids, ",") != "a,b,c" {
		t.Fatalf("query all %v", ids)
	}
	n := 0
	for range c.Telemetry.QueryAll(ctx, "energy.metrics", QueryOptions{}) {
		n++
		break
	}
	if n != 1 || len(f.recorded()) != 4 {
		t.Fatalf("breaking out stops fetching: %d requests", len(f.recorded()))
	}
}

func TestAggregate(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) {
		writeJSON(w, 200, map[string]any{"buckets": []any{
			map[string]any{"start": "2026-12-19T10:00:00Z", "value": nil, "count": 0},
			map[string]any{"start": "2026-12-19T10:05:00Z", "value": 21.5, "count": 2}}})
	})
	c := f.client(t, nil)
	b, err := c.Inference.Aggregate(context.Background(), "m", AggregateOptions{Field: "score", Function: "max", Bucket: "5m"})
	if err != nil || len(b) != 2 || b[0].Value != nil || *b[1].Value != 21.5 || b[1].Count != 2 {
		t.Fatalf("buckets %+v %v", b, err)
	}
	q := f.recorded()[0].query
	for _, want := range []string{"aggregate=max", "field=score", "bucket=5m", "kind=inference"} {
		if !strings.Contains(q, want) {
			t.Errorf("query %q lacks %s", q, want)
		}
	}
}

func TestClosedClient(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) { writeJSON(w, 200, map[string]any{}) })
	c := f.client(t, nil)
	c.Close()
	if _, err := c.Whoami(context.Background()); !errors.Is(err, ErrClosed) {
		t.Fatalf("got %v", err)
	}
	if _, err := c.Telemetry.Publish(context.Background(), "s", map[string]any{}); !errors.Is(err, ErrClosed) {
		t.Fatalf("got %v", err)
	}
}

func TestBackoffIsBounded(t *testing.T) {
	for attempt := 0; attempt < 40; attempt++ {
		if d := backoff(attempt); d < 0 || d > 5*time.Second {
			t.Fatalf("attempt %d: %s", attempt, d)
		}
	}
}
