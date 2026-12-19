package harness

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"
)

// fakeServer answers from a case's script and records every request.
type fakeServer struct {
	rec    recorder
	script *FakeScript
	tok    *tokens
	srv    *httptest.Server

	mu    sync.Mutex
	used  []int // times each rule was used
	conns int   // WebSocket connections so far
	wg    sync.WaitGroup
	ctx   context.Context
	stop  context.CancelFunc
}

func newFakeServer(script *FakeScript, tok *tokens) *fakeServer {
	if script == nil {
		script = &FakeScript{}
	}
	f := &fakeServer{script: script, tok: tok, used: make([]int, len(script.HTTP))}
	f.ctx, f.stop = context.WithCancel(context.Background())
	f.srv = httptest.NewServer(http.HandlerFunc(f.serve))
	return f
}

func (f *fakeServer) URL() string { return f.srv.URL }

func (f *fakeServer) Requests() ([]Recorded, []string) { return f.rec.snapshot() }

func (f *fakeServer) Action(name, client, content string) error {
	if handled, err := tokenActions(f.tok, name, client, content); handled {
		return err
	}
	if name == "rotate_token" {
		_, _, err := f.tok.rotate(client)
		return err
	}
	return errUnknownAction(name)
}

func (f *fakeServer) Close() {
	f.stop()
	f.srv.CloseClientConnections()
	f.srv.Close()
	f.wg.Wait()
}

func (f *fakeServer) serve(w http.ResponseWriter, r *http.Request) {
	f.rec.recordHTTP(r)
	if r.URL.Path == "/v1/stream" {
		f.serveWS(w, r)
		return
	}
	rule := f.pick(r)
	if rule == nil {
		f.rec.unexpectedf("%s %s?%s", r.Method, r.URL.Path, r.URL.RawQuery)
		writeJSON(w, http.StatusNotImplemented, map[string]any{
			"error": map[string]any{"code": "unexpected_request", "message": "The fake server has no rule for this request"}})
		return
	}
	if rule.DelayMS > 0 {
		select {
		case <-time.After(time.Duration(rule.DelayMS) * time.Millisecond):
		case <-r.Context().Done():
			return
		}
	}
	if rule.Drop {
		if hj, ok := w.(http.Hijacker); ok {
			if conn, _, err := hj.Hijack(); err == nil {
				_ = conn.(*net.TCPConn).SetLinger(0) // reset, not a clean close
				conn.Close()
				return
			}
		}
		panic(http.ErrAbortHandler)
	}
	for k, v := range rule.Headers {
		w.Header().Set(k, v)
	}
	status := rule.Status
	if status == 0 {
		status = http.StatusOK
	}
	if rule.Publish != "" {
		writeJSON(w, status, publishAnswer(r, rule.Publish))
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if len(rule.Body) > 0 {
		_, _ = w.Write(rule.Body)
	}
}

func (f *fakeServer) pick(r *http.Request) *Rule {
	f.mu.Lock()
	defer f.mu.Unlock()
	for i := range f.script.HTTP {
		rule := &f.script.HTTP[i]
		if !strings.EqualFold(rule.Method, r.Method) || !pathMatches(rule.Path, r.URL.Path) {
			continue
		}
		if !queryMatches(rule.Query, r.URL.Query()) {
			continue
		}
		if rule.Times > 0 && f.used[i] >= rule.Times {
			continue
		}
		f.used[i]++
		return rule
	}
	return nil
}

func queryMatches(want map[string]string, got url.Values) bool {
	for k, v := range want {
		if v == "" {
			if got.Has(k) {
				return false
			}
			continue
		}
		if got.Get(k) != v {
			return false
		}
	}
	return true
}

func pathMatches(pattern, path string) bool {
	if strings.HasSuffix(pattern, "*") {
		return strings.HasPrefix(path, strings.TrimSuffix(pattern, "*"))
	}
	return pattern == path
}

// publishAnswer answers POST /v1/messages with one result per message.
func publishAnswer(r *http.Request, status string) map[string]any {
	var body struct {
		Messages []map[string]any `json:"messages"`
	}
	_ = json.NewDecoder(r.Body).Decode(&body)
	results := make([]any, 0, len(body.Messages))
	accepted, rejected := 0, 0
	for i, m := range body.Messages {
		res := map[string]any{"index": i, "id": m["id"], "status": status}
		if status == "rejected" {
			rejected++
			res["error"] = map[string]any{"code": "forbidden_stream", "message": "This application may not publish here."}
		} else {
			accepted++
		}
		results = append(results, res)
	}
	return map[string]any{"results": results, "accepted": accepted, "rejected": rejected}
}

func (f *fakeServer) serveWS(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	n := f.conns
	f.conns++
	f.mu.Unlock()
	if n >= len(f.script.WS) {
		// The script is over: later reconnects are refused politely.
		w.Header().Set("Retry-After", "1")
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{
			"error": map[string]any{"code": "shutting_down", "message": "no more scripted connections"}})
		return
	}
	actions := f.script.WS[n]
	if len(actions) > 0 && actions[0].Refuse != 0 {
		writeJSON(w, actions[0].Refuse, map[string]any{
			"error": map[string]any{"code": "refused", "message": "refused by the script"}})
		return
	}
	ws, err := websocket.Accept(w, r, nil)
	if err != nil {
		return
	}
	f.wg.Add(1)
	defer f.wg.Done()
	f.runWS(ws, actions)
}

func (f *fakeServer) runWS(ws *websocket.Conn, actions []WSAction) {
	ctx, cancel := context.WithCancel(f.ctx)
	defer cancel()
	frames := make(chan map[string]any, 64)
	readDone := make(chan struct{})
	go func() {
		defer close(readDone)
		defer close(frames)
		for {
			_, raw, err := ws.Read(ctx)
			if err != nil {
				return
			}
			var frame map[string]any
			if json.Unmarshal(raw, &frame) != nil {
				continue
			}
			f.rec.add(Recorded{Method: "WS", Path: "/v1/stream", Body: frame, At: time.Now()})
			if frame["op"] == "ping" {
				_ = writeFrame(ctx, ws, map[string]any{"type": "pong"})
				continue
			}
			select {
			case frames <- frame:
			default: // nobody awaits it; it is recorded anyway
			}
		}
	}()
	lastSub := ""
	for _, a := range actions {
		switch {
		case len(a.Send) > 0:
			var frame any
			_ = json.Unmarshal(a.Send, &frame)
			if writeFrame(ctx, ws, substitute(frame, lastSub)) != nil {
				return
			}
		case a.Await != "":
			got := false
			timeout := time.After(15 * time.Second)
			for !got {
				select {
				case frame, ok := <-frames:
					if !ok {
						return
					}
					if frame["op"] == a.Await {
						got = true
						if id, _ := frame["id"].(string); id != "" {
							lastSub = id
						}
					}
				case <-timeout:
					f.rec.unexpectedf("WebSocket: client never sent op %q", a.Await)
					_ = ws.Close(websocket.StatusInternalError, "script timeout")
					return
				case <-ctx.Done():
					return
				}
			}
			if a.Reply == "subscribed" {
				if writeFrame(ctx, ws, map[string]any{"type": "subscribed", "id": lastSub}) != nil {
					return
				}
			}
		case a.SleepMS > 0:
			select {
			case <-time.After(time.Duration(a.SleepMS) * time.Millisecond):
			case <-ctx.Done():
				return
			}
		case a.RotateToken != "":
			if _, _, err := f.tok.rotate(a.RotateToken); err != nil {
				f.rec.unexpectedf("WebSocket script: %v", err)
			}
		case a.Close != 0:
			_ = ws.Close(websocket.StatusCode(a.Close), a.Reason)
			return
		}
	}
	// End of script: keep the connection open until the client or the harness ends it.
	select {
	case <-readDone:
	case <-ctx.Done():
		_ = ws.Close(websocket.StatusGoingAway, "harness stopping")
	}
}

// substitute replaces the string "$sub" with the id of the last subscription.
func substitute(v any, sub string) any {
	switch x := v.(type) {
	case string:
		if x == "$sub" {
			return sub
		}
	case map[string]any:
		for k, val := range x {
			x[k] = substitute(val, sub)
		}
	case []any:
		for i, val := range x {
			x[i] = substitute(val, sub)
		}
	}
	return v
}

func writeFrame(ctx context.Context, ws *websocket.Conn, frame any) error {
	raw, err := json.Marshal(frame)
	if err != nil {
		return err
	}
	wctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	return ws.Write(wctx, websocket.MessageText, raw)
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}

type errUnknownAction string

func (e errUnknownAction) Error() string { return "unknown harness action " + strconv.Quote(string(e)) }
