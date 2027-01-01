package harness

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func decode(t *testing.T, s string) any {
	t.Helper()
	var v any
	if err := json.Unmarshal([]byte(s), &v); err != nil {
		t.Fatalf("bad JSON %s: %v", s, err)
	}
	return v
}

func TestMatch(t *testing.T) {
	cases := []struct {
		want, got string
		ok        bool
	}{
		{`{"a":1}`, `{"a":1,"b":2}`, true},
		{`{"a":1}`, `{"a":2}`, false},
		{`{"a":null}`, `{}`, true},
		{`{"a":null}`, `{"a":0}`, false},
		{`[1,2]`, `[1,2]`, true},
		{`[1,2]`, `[1,2,3]`, false},
		{`{"$len":3}`, `[1,2,3]`, true},
		{`{"$len":{"$gte":2}}`, `[1]`, false},
		{`{"$gte":5,"$lt":10}`, `7`, true},
		{`{"$gte":5}`, `"7"`, false},
		{`{"$exists":true}`, `null`, false},
		{`{"$pattern":"^ab"}`, `"abc"`, true},
		{`{"$oneOf":["stored","accepted"]}`, `"accepted"`, true},
		{`{"$oneOf":["stored","accepted"]}`, `"rejected"`, false},
		{`{"$each":{"s":"x"}}`, `[{"s":"x"},{"s":"x","t":1}]`, true},
		{`{"$each":{"s":"x"}}`, `[{"s":"x"},{"s":"y"}]`, false},
		{`{"$contains":[{"n":2}]}`, `[{"n":1},{"n":2}]`, true},
		{`{"$contains":[{"n":3}]}`, `[{"n":1},{"n":2}]`, false},
		{`{"$sum":{"count":5}}`, `[{"count":2},{"count":3},{"x":1}]`, true},
		{`{"$not":"a"}`, `"b"`, true},
		{`"1"`, `1`, false},
		{`true`, `true`, true},
		{`2.5`, `2.5`, true},
		{`{"seq":1000000000}`, `{"seq":1000000001}`, false},
		{`{"seq":1000000000}`, `{"seq":1000000000.5}`, false},
		{`{"avg":21}`, `{"avg":21.000000000000004}`, false},
		{`{"avg":21.5}`, `{"avg":21.500000000000004}`, true},
		{`{"events":{"$len":0}}`, `{"events":[]}`, true},
		{`{"events":{"$len":0}}`, `{}`, false},
		{`{"events":{"$len":0}}`, `{"events":null}`, false},
	}
	for _, c := range cases {
		diffs := Match(decode(t, c.want), decode(t, c.got))
		if (len(diffs) == 0) != c.ok {
			t.Errorf("Match(%s, %s): ok=%v want %v, diffs %v", c.want, c.got, len(diffs) == 0, c.ok, diffs)
		}
	}
}

func TestMatchSubsequence(t *testing.T) {
	want := decode(t, `[{"op":"subscribe"},{"op":"subscribe"}]`).([]any)
	if ok, _ := MatchSubsequence(want, decode(t, `[{"op":"subscribe"},{"op":"ping"},{"op":"subscribe"}]`).([]any)); !ok {
		t.Fatal("subsequence with a gap should match")
	}
	if ok, at := MatchSubsequence(want, decode(t, `[{"op":"subscribe"}]`).([]any)); ok || at != 1 {
		t.Fatalf("missing second element: ok=%v at=%d", ok, at)
	}
}

func TestResolver(t *testing.T) {
	dir := t.TempDir()
	tok, err := newTokens(dir, &Case{Clients: map[string]ClientDef{"meter": {App: "meter", TokenFile: true}}})
	if err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 12, 19, 10, 0, 0, 0, time.UTC)
	r := &resolver{now: now, tokens: tok, endpoint: "http://127.0.0.1:1"}
	got, err := r.value(decode(t, `{"a":"$now-10m","b":"$now+1h","c":"$token:meter","d":"$token:meter#2","e":"$endpoint","f":"$sub","g":"$$x"}`))
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]any{"a": "2026-12-19T09:50:00.000Z", "b": "2026-12-19T11:00:00.000Z", "c": "mca_conf_meter_1",
		"d": "mca_conf_meter_2", "e": "http://127.0.0.1:1", "f": "$sub", "g": "$$x"}
	if diffs := Match(any(want), got); len(diffs) > 0 {
		t.Fatal(diffs)
	}
	if _, err := r.value("$token:nobody"); err == nil {
		t.Fatal("unknown client must fail")
	}
	raw, _ := os.ReadFile(filepath.Join(dir, "token-meter"))
	if strings.TrimSpace(string(raw)) != "mca_conf_meter_1" {
		t.Fatalf("token file holds %q", raw)
	}
	if _, _, err := tok.rotate("meter"); err != nil {
		t.Fatal(err)
	}
	raw, _ = os.ReadFile(filepath.Join(dir, "token-meter"))
	if strings.TrimSpace(string(raw)) != "mca_conf_meter_2" {
		t.Fatalf("rotated token file holds %q", raw)
	}
}

func TestFakeServerRules(t *testing.T) {
	script := &FakeScript{HTTP: []Rule{
		{Method: "POST", Path: "/v1/messages", Times: 1, Status: 503, Headers: map[string]string{"Retry-After": "2"}},
		{Method: "POST", Path: "/v1/messages", Publish: "stored"},
		{Method: "GET", Path: "/v1/streams/*", Query: map[string]string{"cursor": ""}, Body: json.RawMessage(`{"page":1}`)},
		{Method: "GET", Path: "/v1/streams/*", Query: map[string]string{"cursor": "c2"}, Body: json.RawMessage(`{"page":2}`)},
	}}
	f := newFakeServer(script, &tokens{values: map[string][]string{}})
	defer f.Close()
	post := func() *http.Response {
		resp, err := http.Post(f.URL()+"/v1/messages", "application/json",
			strings.NewReader(`{"messages":[{"id":"a","stream":"x","data":{}},{"id":"b","stream":"x","data":{}}]}`))
		if err != nil {
			t.Fatal(err)
		}
		return resp
	}
	if r := post(); r.StatusCode != 503 || r.Header.Get("Retry-After") != "2" {
		t.Fatalf("first answer %d %q", r.StatusCode, r.Header.Get("Retry-After"))
	}
	r := post()
	var body struct {
		Results []map[string]any `json:"results"`
	}
	_ = json.NewDecoder(r.Body).Decode(&body)
	if len(body.Results) != 2 || body.Results[1]["id"] != "b" || body.Results[1]["status"] != "stored" {
		t.Fatalf("publish answer %v", body.Results)
	}
	get := func(q string) string {
		resp, err := http.Get(f.URL() + "/v1/streams/x/data" + q)
		if err != nil {
			t.Fatal(err)
		}
		var v map[string]any
		_ = json.NewDecoder(resp.Body).Decode(&v)
		return short(v)
	}
	if got := get("?limit=2"); got != `{"page":1}` {
		t.Fatalf("page 1: %s", got)
	}
	if got := get("?cursor=c2"); got != `{"page":2}` {
		t.Fatalf("page 2: %s", got)
	}
	resp, _ := http.Get(f.URL() + "/nothing")
	if resp.StatusCode != http.StatusNotImplemented {
		t.Fatalf("unmatched request: %d", resp.StatusCode)
	}
	requests, unexpected := f.Requests()
	if len(requests) != 5 || len(unexpected) != 1 {
		t.Fatalf("recorded %d requests, %d unexpected", len(requests), len(unexpected))
	}
	one := 2
	problems := checkRequests(RequestAssertion{Method: "POST", Path: "/v1/messages", Count: &Bounds{Min: &one, Max: &one},
		SameMessageIDs: true, BatchSizes: []int{2, 2}, MessageIDPattern: "^[ab]$"}, requests)
	if len(problems) > 0 {
		t.Fatal(problems)
	}
	problems = checkRequests(RequestAssertion{Method: "GET", Path: "/v1/streams/*",
		Queries: []map[string]any{{"limit": "2", "cursor": nil}, {"cursor": "c2"}}}, requests)
	if len(problems) > 0 {
		t.Fatal(problems)
	}
	if problems = checkRequests(RequestAssertion{Method: "POST", Path: "/v1/messages", BatchSizes: []int{1}}, requests); len(problems) == 0 {
		t.Fatal("wrong batch sizes must be reported")
	}
}

func TestFakeServerDrop(t *testing.T) {
	f := newFakeServer(&FakeScript{HTTP: []Rule{{Method: "GET", Path: "/v1/whoami", Drop: true}}}, &tokens{})
	defer f.Close()
	if _, err := http.Get(f.URL() + "/v1/whoami"); err == nil {
		t.Fatal("a dropped request must fail on the client")
	}
}

func TestFakeServerWebSocket(t *testing.T) {
	script := &FakeScript{WS: [][]WSAction{
		{{Send: json.RawMessage(`{"type":"ready"}`)}, {Await: "subscribe", Reply: "subscribed"},
			{Send: json.RawMessage(`{"type":"event","subscription":"$sub","event":{"id":"e1"}}`)}, {Close: 4008}},
		{{Refuse: 401}},
	}}
	f := newFakeServer(script, &tokens{})
	defer f.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	url := "ws" + strings.TrimPrefix(f.URL(), "http") + "/v1/stream"
	ws, _, err := websocket.Dial(ctx, url, nil)
	if err != nil {
		t.Fatal(err)
	}
	read := func() map[string]any {
		_, raw, err := ws.Read(ctx)
		if err != nil {
			t.Fatal(err)
		}
		var v map[string]any
		_ = json.Unmarshal(raw, &v)
		return v
	}
	if read()["type"] != "ready" {
		t.Fatal("first frame must be ready")
	}
	_ = ws.Write(ctx, websocket.MessageText, []byte(`{"op":"subscribe","id":"s-1","stream":"x"}`))
	if got := read(); got["type"] != "subscribed" || got["id"] != "s-1" {
		t.Fatalf("subscribed frame: %v", got)
	}
	if got := read(); got["subscription"] != "s-1" {
		t.Fatalf("event frame: %v", got)
	}
	_, _, err = ws.Read(ctx)
	if websocket.CloseStatus(err) != 4008 {
		t.Fatalf("want close 4008, got %v", err)
	}
	if _, resp, err := websocket.Dial(ctx, url, nil); err == nil || resp == nil || resp.StatusCode != 401 {
		t.Fatalf("second connection must be refused with 401, got %v", err)
	}
	if _, resp, _ := websocket.Dial(ctx, url, nil); resp == nil || resp.StatusCode != 503 {
		t.Fatal("connections after the script are refused with 503")
	}
	requests, _ := f.Requests()
	frames := 0
	for _, r := range requests {
		if r.Method == "WS" {
			frames++
		}
	}
	if frames != 1 {
		t.Fatalf("recorded %d client frames, want 1", frames)
	}
}

func TestLoadCases(t *testing.T) {
	cases, err := LoadCases("../../cases")
	if err != nil {
		t.Fatal(err)
	}
	if len(cases) < 40 {
		t.Fatalf("only %d cases", len(cases))
	}
	ops := map[string]bool{}
	var walk func([]any)
	walk = func(steps []any) {
		for _, s := range steps {
			m := s.(map[string]any)
			ops[m["op"].(string)] = true
			if d, ok := m["during"].([]any); ok {
				walk(d)
			}
		}
	}
	for _, c := range cases {
		var steps []any
		for _, raw := range c.Steps {
			steps = append(steps, decode(t, string(raw)))
		}
		walk(steps)
	}
	for _, op := range []string{"configure", "whoami", "publish", "publish_many", "query", "query_all", "aggregate",
		"subscribe", "send_command", "get_command", "wait_command", "call_command", "handle_commands", "harness"} {
		if !ops[op] {
			t.Errorf("no case uses op %s", op)
		}
	}
	dir := t.TempDir()
	_ = os.WriteFile(filepath.Join(dir, "bad.json"), []byte(`{"server":"real","steps":[{}],"surprise":1}`), 0o600)
	if _, err := LoadCases(dir); err == nil {
		t.Fatal("unknown fields must be refused")
	}
}

func TestEmptyRequestChecksAreKept(t *testing.T) {
	var a RequestAssertion
	if err := json.Unmarshal([]byte(`{"method":"POST","path":"/v1/messages","bodies":{"equals":[]},"tokens":[],"batch_sizes":[]}`), &a); err != nil {
		t.Fatal(err)
	}
	r := &resolver{now: time.Now()}
	resolved, err := r.copy(a)
	if err != nil {
		t.Fatal(err)
	}
	var back RequestAssertion
	raw, _ := json.Marshal(resolved)
	if err := json.Unmarshal(raw, &back); err != nil {
		t.Fatal(err)
	}
	if back.Bodies.Equals == nil || back.Tokens == nil || back.BatchSizes == nil {
		t.Fatalf("empty checks were lost: %s", raw)
	}
	recorded := []Recorded{{Method: "POST", Path: "/v1/messages", Body: map[string]any{"messages": []any{map[string]any{"id": "m1"}}}, At: time.Now()}}
	if problems := checkRequests(back, recorded); len(problems) == 0 {
		t.Fatal("an empty expectation matched a recorded request")
	}
}

func TestLoadCaseRefusesNegativeGapIndexes(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "bad.json")
	body := `{"server":"fake","steps":[{"op":"whoami","client":"a"}],` +
		`"requests":[{"method":"GET","path":"/v1/whoami","gap":{"between":[-1,0],"min_ms":1}}]}`
	if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadCase(p); err == nil || !strings.Contains(err.Error(), "between") {
		t.Fatalf("want an error about gap.between, got %v", err)
	}
}

func TestWaitTokenStopsAtTheCaseDeadline(t *testing.T) {
	stall := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { <-stall }))
	defer srv.Close()
	defer close(stall)
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	s := &realServer{direct: srv.URL, ctx: ctx}
	start := time.Now()
	if err := s.waitToken("t", true); err == nil {
		t.Fatal("want an error from a stalled probe")
	}
	if d := time.Since(start); d > 2*time.Second {
		t.Fatalf("waitToken ran %s past a 300ms case deadline", d)
	}
}

func TestLaunchTakesNewPortsOnlyWhenOneWasTaken(t *testing.T) {
	for message, want := range map[string]int{"bind: address already in use": 3, "bad configuration": 1} {
		dir := t.TempDir()
		starts := filepath.Join(dir, "starts")
		binary := filepath.Join(dir, "dataplane")
		script := "#!/bin/sh\necho \"$DATAPLANE_HTTP_ADDR\" >> " + starts + "\necho '" + message + "'\nexit 1\n"
		if err := os.WriteFile(binary, []byte(script), 0o755); err != nil {
			t.Fatal(err)
		}
		s := &realServer{logf: filepath.Join(dir, "log")}
		begin := time.Now()
		if _, err := s.launch(context.Background(), binary); err == nil || !strings.Contains(err.Error(), message) {
			t.Fatalf("want an error with the log, got %v", err)
		}
		if d := time.Since(begin); d > 5*time.Second {
			t.Errorf("%q: waited %s for a data plane that had stopped", message, d)
		}
		raw, _ := os.ReadFile(starts)
		if got := strings.Count(string(raw), "\n"); got != want {
			t.Errorf("%q: started %d times, want %d", message, got, want)
		}
	}
}
