package meteorcloud

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// wsFake serves /v1/stream with a script per connection and answers acks.
type wsFake struct {
	t        *testing.T
	srv      *httptest.Server
	conns    atomic.Int32
	script   func(ctx context.Context, n int, ws *wsConn)
	mu       sync.Mutex
	acks     []map[string]any
	tokens   []string
	refuse   map[int]int
	ackCode  int
	ackState string // state in the answer to an ack, RECEIVED by default
}

type wsConn struct {
	ws     *websocket.Conn
	frames chan map[string]any
}

func (c *wsConn) send(ctx context.Context, v any) {
	raw, _ := json.Marshal(v)
	_ = c.ws.Write(ctx, websocket.MessageText, raw)
}

// await returns the next client frame with this op.
func (c *wsConn) await(ctx context.Context, op string) map[string]any {
	for {
		select {
		case f, ok := <-c.frames:
			if !ok {
				return nil
			}
			if f["op"] == op {
				return f
			}
		case <-ctx.Done():
			return nil
		}
	}
}

func newWSFake(t *testing.T, script func(ctx context.Context, n int, ws *wsConn)) *wsFake {
	f := &wsFake{t: t, script: script, refuse: map[int]int{}}
	f.srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/ack") {
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			body["id"] = strings.Split(r.URL.Path, "/")[3]
			f.mu.Lock()
			f.acks = append(f.acks, body)
			code, state := f.ackCode, f.ackState
			f.mu.Unlock()
			if code != 0 {
				writeJSON(w, code, errBody("refused"))
				return
			}
			if state == "" {
				state = "RECEIVED"
			}
			writeJSON(w, 200, map[string]any{"id": body["id"], "state": state})
			return
		}
		if r.URL.Path != "/v1/stream" {
			http.NotFound(w, r)
			return
		}
		n := int(f.conns.Add(1))
		f.mu.Lock()
		f.tokens = append(f.tokens, r.Header.Get("Authorization"))
		status := f.refuse[n]
		f.mu.Unlock()
		if status != 0 {
			writeJSON(w, status, errBody("refused"))
			return
		}
		ws, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		ctx, cancel := context.WithCancel(r.Context())
		defer cancel()
		c := &wsConn{ws: ws, frames: make(chan map[string]any, 64)}
		go func() {
			defer close(c.frames)
			for {
				_, raw, err := ws.Read(ctx)
				if err != nil {
					cancel()
					return
				}
				var fr map[string]any
				_ = json.Unmarshal(raw, &fr)
				c.frames <- fr
			}
		}()
		c.send(ctx, map[string]any{"type": "ready", "identity": map[string]any{}})
		script(ctx, n, c)
		<-ctx.Done()
	}))
	t.Cleanup(f.srv.Close)
	return f
}

func (f *wsFake) client(t *testing.T, mod func(*Config)) *Client {
	cfg := Config{Endpoint: f.srv.URL, Token: "mca_ws", RetryTime: 3 * time.Second, Timeout: 3 * time.Second,
		ReconnectMaxDelay: time.Second}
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

func (f *wsFake) ackList() []map[string]any {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]map[string]any(nil), f.acks...)
}

func event(sub any, i int) map[string]any {
	return map[string]any{"type": "event", "subscription": sub, "event": map[string]any{
		"id": fmt.Sprintf("e%d", i), "stream": "energy.metrics", "kind": "telemetry", "time": "2026-12-19T10:00:00Z",
		"data": map[string]any{"i": i}}}
}

func TestSubscribeReceivesAndResubscribes(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		sub := c.await(ctx, "subscribe")
		if sub == nil {
			return
		}
		c.send(ctx, map[string]any{"type": "subscribed", "id": sub["id"]})
		c.send(ctx, event(sub["id"], n))
		if n == 1 {
			_ = c.ws.Close(4008, "slow_consumer")
		}
	})
	c := f.client(t, nil)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	sub, err := c.Telemetry.Subscribe(ctx, "energy.*", SubscribeOptions{DeviceID: "dev-1"})
	if err != nil {
		t.Fatal(err)
	}
	for want := 1; want <= 2; want++ {
		ev, err := sub.Next(ctx)
		if err != nil || ev.ID != fmt.Sprintf("e%d", want) {
			t.Fatalf("event %d: %+v %v", want, ev, err)
		}
	}
	if !c.Connected() {
		t.Fatal("connected after the reconnect")
	}
	sub.Close()
	if _, err := sub.Next(ctx); !errors.Is(err, ErrClosed) {
		t.Fatalf("after close: %v", err)
	}
}

func TestSubscribeRefused(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		sub := c.await(ctx, "subscribe")
		c.send(ctx, map[string]any{"type": "error", "id": sub["id"], "code": "forbidden_stream", "message": "no"})
	})
	c := f.client(t, nil)
	_, err := c.Telemetry.Subscribe(context.Background(), "billing.x", SubscribeOptions{})
	var e *Error
	if !errors.Is(err, ErrPermission) || !errors.As(err, &e) || e.Code != "forbidden_stream" {
		t.Fatalf("got %v", err)
	}
}

func TestSubscribeRefusedAfterReconnectEndsIt(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		sub := c.await(ctx, "subscribe")
		if n == 1 {
			c.send(ctx, map[string]any{"type": "subscribed", "id": sub["id"]})
			_ = c.ws.Close(websocket.StatusGoingAway, "restart")
			return
		}
		c.send(ctx, map[string]any{"type": "error", "id": sub["id"], "code": "forbidden_stream", "message": "revoked"})
	})
	c := f.client(t, nil)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	sub, err := c.Telemetry.Subscribe(ctx, "energy.metrics", SubscribeOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := sub.Next(ctx); !errors.Is(err, ErrPermission) {
		t.Fatalf("got %v", err)
	}
	if !errors.Is(sub.Err(), ErrPermission) {
		t.Fatal("Err must say why")
	}
}

func TestBackpressureDoesNotDrop(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		sub := c.await(ctx, "subscribe")
		c.send(ctx, map[string]any{"type": "subscribed", "id": sub["id"]})
		for i := 0; i < 50; i++ {
			c.send(ctx, event(sub["id"], i))
		}
	})
	c := f.client(t, func(c *Config) { c.SubscriptionBuffer = 2 })
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	sub, err := c.Telemetry.Subscribe(ctx, "energy.metrics", SubscribeOptions{})
	if err != nil {
		t.Fatal(err)
	}
	i := 0
	for ev, err := range sub.All(ctx) {
		if err != nil {
			t.Fatal(err)
		}
		if ev.ID != fmt.Sprintf("e%d", i) {
			t.Fatalf("event %d is %s", i, ev.ID)
		}
		i++
		time.Sleep(2 * time.Millisecond)
		if i == 50 {
			break
		}
	}
}

func TestReconnectAfter4401RereadsTokenAndRefusalBacksOff(t *testing.T) {
	var f *wsFake
	f = newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		if n == 1 {
			_ = c.ws.Close(4401, "credential_revoked")
		}
	})
	f.refuse[2] = 503
	c := f.client(t, nil)
	if err := c.Start(); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(10 * time.Second)
	for f.conns.Load() < 3 && time.Now().Before(deadline) {
		time.Sleep(20 * time.Millisecond)
	}
	if f.conns.Load() < 3 {
		t.Fatalf("only %d connections", f.conns.Load())
	}
}

func TestHandlersRunOnceAndAcknowledge(t *testing.T) {
	cmd := map[string]any{"type": "command", "command": map[string]any{"id": "c1", "name": "set_mode",
		"payload": map[string]any{"mode": "eco"}, "state": "DISPATCHED"}}
	other := map[string]any{"type": "command", "command": map[string]any{"id": "c2", "name": "reboot", "state": "DISPATCHED"}}
	broken := map[string]any{"type": "command", "command": map[string]any{"id": "c3", "name": "broken", "state": "DISPATCHED"}}
	scalar := map[string]any{"type": "command", "command": map[string]any{"id": "c4", "name": "count", "state": "DISPATCHED"}}
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		c.send(ctx, cmd)
		c.send(ctx, other)
		c.send(ctx, broken)
		c.send(ctx, scalar)
		time.Sleep(300 * time.Millisecond)
		c.send(ctx, cmd) // delivered again after it finished
	})
	c := f.client(t, nil)
	var calls atomic.Int32
	c.Commands.Handle("set_mode", func(ctx context.Context, cmd *Command) (any, error) {
		calls.Add(1)
		var p struct{ Mode string }
		_ = cmd.Decode(&p)
		return map[string]string{"mode": p.Mode}, nil
	})
	c.Commands.Handle("broken", func(ctx context.Context, cmd *Command) (any, error) { panic("valve stuck") })
	c.Commands.Handle("count", func(ctx context.Context, cmd *Command) (any, error) { return 42, nil })
	if err := c.Start(); err != nil {
		t.Fatal(err)
	}
	time.Sleep(900 * time.Millisecond)
	if calls.Load() != 1 {
		t.Fatalf("handler ran %d times", calls.Load())
	}
	byID := map[string][]string{}
	results := map[string]string{}
	for _, a := range f.ackList() {
		id := a["id"].(string)
		byID[id] = append(byID[id], a["status"].(string))
		if r, ok := a["result"]; ok {
			raw, _ := json.Marshal(r)
			results[id] = string(raw)
		}
		if e, ok := a["error"].(string); ok {
			results[id] = e
		}
	}
	if got := strings.Join(byID["c1"], ","); got != "received,executing,succeeded,succeeded" {
		t.Fatalf("c1 acks %s", got)
	}
	if results["c1"] != `{"mode":"eco"}` || results["c4"] != `{"value":42}` {
		t.Fatalf("results %v", results)
	}
	if got := strings.Join(byID["c2"], ","); got != "received,failed" || !strings.Contains(results["c2"], "reboot") {
		t.Fatalf("no handler: %s %q", got, results["c2"])
	}
	if !strings.HasSuffix(strings.Join(byID["c3"], ","), "failed") || !strings.Contains(results["c3"], "valve stuck") {
		t.Fatalf("panic: %v %q", byID["c3"], results["c3"])
	}
}

func TestRefusedReceiptDoesNotRun(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		c.send(ctx, map[string]any{"type": "command", "command": map[string]any{"id": "c1", "name": "x", "state": "DISPATCHED"}})
	})
	f.ackCode = 403
	c := f.client(t, nil)
	var ran atomic.Bool
	c.Commands.Handle("*", func(ctx context.Context, cmd *Command) (any, error) { ran.Store(true); return nil, nil })
	_ = c.Start()
	time.Sleep(500 * time.Millisecond)
	if ran.Load() {
		t.Fatal("a refused receipt must not run the handler")
	}
}

func TestCloseDrainsRunningHandlers(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		c.send(ctx, map[string]any{"type": "command", "command": map[string]any{"id": "c1", "name": "slow", "state": "DISPATCHED"}})
	})
	c := f.client(t, nil)
	started := make(chan struct{})
	c.Commands.Handle("slow", func(ctx context.Context, cmd *Command) (any, error) {
		close(started)
		time.Sleep(300 * time.Millisecond)
		return map[string]bool{"done": true}, nil
	})
	ctx, cancel := context.WithCancel(context.Background())
	go func() { <-started; cancel() }()
	if err := c.Run(ctx); err != nil {
		t.Fatal(err)
	}
	acks := f.ackList()
	if len(acks) == 0 || acks[len(acks)-1]["status"] != "succeeded" {
		t.Fatalf("the running handler must finish and report: %v", acks)
	}
	if _, err := c.Telemetry.Subscribe(context.Background(), "x", SubscribeOptions{}); !errors.Is(err, ErrClosed) {
		t.Fatalf("after close: %v", err)
	}
}

func TestSendWaitCall(t *testing.T) {
	var gets atomic.Int32
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) {
		switch {
		case r.Method == "POST" && r.URL.Path == "/v1/commands":
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			writeJSON(w, 202, map[string]any{"id": "c1", "name": body["name"], "state": "PENDING", "application": body["application"]})
		case r.URL.Path == "/v1/commands/c1":
			if gets.Add(1) < 3 {
				writeJSON(w, 200, map[string]any{"id": "c1", "state": "EXECUTING"})
				return
			}
			writeJSON(w, 200, map[string]any{"id": "c1", "state": "SUCCEEDED", "result": map[string]any{"ok": true}})
		case r.URL.Path == "/v1/commands/stuck":
			writeJSON(w, 200, map[string]any{"id": "stuck", "state": "RECEIVED"})
		}
	})
	c := f.client(t, nil)
	ctx := context.Background()
	res, err := c.Commands.Call(ctx, "meter", "set_mode", map[string]string{"mode": "eco"}, CallOptions{Timeout: 10 * time.Second, DeviceID: "dev-1"})
	if err != nil || string(res) != `{"ok":true}` {
		t.Fatalf("call %s %v", res, err)
	}
	body := f.recorded()[0].body
	if body["timeout_seconds"] != float64(10) || body["expires_in_seconds"] != float64(10) || body["device_id"] != "dev-1" ||
		len(body["idempotency_key"].(string)) < 16 {
		t.Fatalf("send body %v", body)
	}
	start := time.Now()
	_, err = c.Commands.Wait(ctx, "stuck", 700*time.Millisecond)
	var e *Error
	if !errors.Is(err, ErrCommandTimeout) || !errors.Is(err, ErrCommand) || !errors.As(err, &e) || e.Command == nil ||
		e.Command.State != "RECEIVED" || time.Since(start) > 2*time.Second {
		t.Fatalf("wait timeout: %v after %s", err, time.Since(start))
	}
}

func TestCallFailed(t *testing.T) {
	f := newFake(t, func(w http.ResponseWriter, r *http.Request, _ int) {
		if r.Method == "POST" {
			writeJSON(w, 202, map[string]any{"id": "c1", "state": "PENDING"})
			return
		}
		writeJSON(w, 200, map[string]any{"id": "c1", "state": "FAILED", "error": "valve stuck"})
	})
	c := f.client(t, nil)
	_, err := c.Commands.Call(context.Background(), "meter", "x", nil, CallOptions{Timeout: 5 * time.Second})
	var e *Error
	if !errors.Is(err, ErrCommand) || errors.Is(err, ErrCommandTimeout) || !errors.As(err, &e) || e.Code != "failed" || e.Message != "valve stuck" {
		t.Fatalf("got %v", err)
	}
}

func TestReceiptShowingEndedCommandDoesNotRun(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		c.send(ctx, map[string]any{"type": "command", "command": map[string]any{"id": "c1", "name": "x", "state": "DISPATCHED"}})
	})
	f.ackState = "TIMEOUT"
	c := f.client(t, nil)
	var ran atomic.Bool
	c.Commands.Handle("*", func(ctx context.Context, cmd *Command) (any, error) { ran.Store(true); return nil, nil })
	_ = c.Start()
	time.Sleep(500 * time.Millisecond)
	if ran.Load() {
		t.Fatal("a command that already ended must not run")
	}
	if acks := f.ackList(); len(acks) != 1 || acks[0]["status"] != "received" {
		t.Fatalf("only the receipt is sent: %v", acks)
	}
}

func TestCommandsHandledWhenSubscribeOpensTheConnection(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		sub := c.await(ctx, "subscribe")
		c.send(ctx, map[string]any{"type": "subscribed", "id": sub["id"]})
		c.send(ctx, map[string]any{"type": "command", "command": map[string]any{"id": "c1", "name": "x", "state": "DISPATCHED"}})
	})
	c := f.client(t, nil)
	ran := make(chan struct{})
	c.Commands.Handle("x", func(ctx context.Context, cmd *Command) (any, error) { close(ran); return nil, nil })
	if _, err := c.Telemetry.Subscribe(context.Background(), "energy.metrics", SubscribeOptions{}); err != nil {
		t.Fatal(err)
	}
	select {
	case <-ran:
	case <-time.After(3 * time.Second):
		t.Fatal("a command that arrives before Start must reach its handler")
	}
}

func TestHandlerMayUseClientWhileClosing(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {
		c.send(ctx, map[string]any{"type": "command", "command": map[string]any{"id": "c1", "name": "slow", "state": "DISPATCHED"}})
	})
	c := f.client(t, nil)
	started := make(chan struct{})
	var callErr error
	c.Commands.Handle("slow", func(ctx context.Context, cmd *Command) (any, error) {
		close(started)
		time.Sleep(200 * time.Millisecond) // Close is draining by now
		_, callErr = c.Whoami(ctx)
		return nil, nil
	})
	ctx, cancel := context.WithCancel(context.Background())
	go func() { <-started; cancel() }()
	if err := c.Run(ctx); err != nil {
		t.Fatal(err)
	}
	if errors.Is(callErr, ErrClosed) {
		t.Fatal("a running handler must still be able to use the client during the drain")
	}
	if _, err := c.Whoami(context.Background()); !errors.Is(err, ErrClosed) {
		t.Fatalf("after close: %v", err)
	}
}

func TestSubscribeFailsWhenConnectionRefused(t *testing.T) {
	f := newWSFake(t, func(ctx context.Context, n int, c *wsConn) {})
	for i := 1; i <= 5; i++ {
		f.refuse[i] = 401
	}
	c := f.client(t, func(cfg *Config) { cfg.Timeout = 4 * time.Second })
	start := time.Now()
	_, err := c.Telemetry.Subscribe(context.Background(), "energy.metrics", SubscribeOptions{})
	if !errors.Is(err, ErrAuthentication) {
		t.Fatalf("want ErrAuthentication, got %v", err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatalf("Subscribe waited %v instead of failing at once", time.Since(start))
	}
}
