// Command conformance-runner drives the Go SDK through the shared conformance
// cases (sdk/conformance). The harness starts it with a resolved case file and a
// result path; it writes what each step returned and the harness compares.
//
//	conformance-runner --capabilities
//	conformance-runner <case.json> <result.json>
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"time"

	meteorcloud "github.com/meteor-edge/meteor-cloud/sdk/go"
)

var capabilities = []string{}

type step map[string]any

func (s step) str(k string) string { v, _ := s[k].(string); return v }

func (s step) num(k string, d float64) float64 {
	if v, ok := s[k].(float64); ok {
		return v
	}
	return d
}

func (s step) has(k string) bool { _, ok := s[k]; return ok }

func (s step) time(k string) time.Time {
	v := s.str(k)
	if v == "" {
		return time.Time{}
	}
	t, err := time.Parse(time.RFC3339Nano, v)
	if err != nil {
		panic(fmt.Sprintf("bad time %q", v))
	}
	return t
}

func (s step) where() map[string]any { m, _ := s["where"].(map[string]any); return m }

type clientSpec struct {
	Endpoint     string  `json:"endpoint"`
	Token        string  `json:"token"`
	TokenFile    string  `json:"token_file"`
	RetryTime    float64 `json:"retry_time"`
	Timeout      float64 `json:"timeout"`
	Buffer       int     `json:"buffer"`
	PollInterval float64 `json:"poll_interval"`
}

type runner struct {
	ctx         context.Context
	control     string
	specs       map[string]clientSpec
	clients     map[string]*meteorcloud.Client
	lastCursor  string
	lastCommand string
}

func seconds(v float64) time.Duration { return time.Duration(v * float64(time.Second)) }

func (r *runner) client(name string) *meteorcloud.Client {
	if c, ok := r.clients[name]; ok {
		return c
	}
	spec, ok := r.specs[name]
	if !ok {
		panic("unknown client " + name)
	}
	c, err := meteorcloud.New(meteorcloud.Config{
		Endpoint: spec.Endpoint, Token: spec.Token, TokenFile: spec.TokenFile,
		RetryTime: seconds(spec.RetryTime), Timeout: seconds(spec.Timeout), SubscriptionBuffer: spec.Buffer,
	}, meteorcloud.WithLogger(slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelWarn}))))
	if err != nil {
		panic(err)
	}
	r.clients[name] = c
	return c
}

func (r *runner) streams(s step) *meteorcloud.Streams {
	c := r.client(s.str("client"))
	switch s.str("kind") {
	case "event":
		return c.Events
	case "inference":
		return c.Inference
	}
	return c.Telemetry
}

func errorOf(err error) map[string]any {
	class := "other"
	for _, k := range []struct {
		err  error
		name string
	}{
		{meteorcloud.ErrConfiguration, "configuration"}, {meteorcloud.ErrAuthentication, "authentication"},
		{meteorcloud.ErrPermission, "permission"}, {meteorcloud.ErrValidation, "validation"},
		{meteorcloud.ErrNotFound, "not_found"}, {meteorcloud.ErrRateLimited, "rate_limited"},
		{meteorcloud.ErrUnavailable, "unavailable"}, {meteorcloud.ErrPublish, "publish"},
		{meteorcloud.ErrCommandTimeout, "command_timeout"}, {meteorcloud.ErrCommand, "command"},
		{meteorcloud.ErrClosed, "closed"}, {context.DeadlineExceeded, "timeout"},
	} {
		if errors.Is(err, k.err) {
			class = k.name
			break
		}
	}
	code := ""
	var e *meteorcloud.Error
	if errors.As(err, &e) {
		code = e.Code
	}
	return map[string]any{"class": class, "code": code, "message": err.Error()}
}

type unsupported string

func (r *runner) run(steps []step) []map[string]any {
	out := make([]map[string]any, 0, len(steps))
	for _, s := range steps {
		out = append(out, r.runStep(s))
	}
	return out
}

func (r *runner) runStep(s step) (outcome map[string]any) {
	outcome = map[string]any{"op": s.str("op")}
	start := time.Now()
	defer func() {
		if p := recover(); p != nil {
			if u, ok := p.(unsupported); ok {
				outcome["error"] = map[string]any{"class": "unsupported", "code": string(u), "message": "op not supported"}
			} else {
				outcome["error"] = map[string]any{"class": "other", "code": "panic", "message": fmt.Sprint(p)}
			}
		}
		outcome["elapsed_ms"] = time.Since(start).Milliseconds()
	}()
	value, err := r.op(s, outcome)
	if err != nil {
		outcome["error"] = errorOf(err)
	} else {
		outcome["value"] = value
	}
	return outcome
}

func eventMap(e meteorcloud.Event) map[string]any {
	m := map[string]any{"id": e.ID, "stream": e.Stream, "kind": e.Kind, "type": e.Type, "data": e.Map(),
		"application": nilIfEmpty(e.Application), "device_id": nilIfEmpty(e.DeviceID),
		"environment": nilIfEmpty(e.Environment), "organization_id": e.OrganizationID,
		"time": e.Time.UTC().Format("2006-01-02T15:04:05.000Z")}
	if e.Seq != nil {
		m["seq"] = *e.Seq
	}
	return m
}

func nilIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func events(list []meteorcloud.Event) []any {
	out := make([]any, 0, len(list))
	for _, e := range list {
		out = append(out, eventMap(e))
	}
	return out
}

func (r *runner) op(s step, outcome map[string]any) (any, error) {
	ctx := r.ctx
	switch s.str("op") {
	case "configure":
		env := map[string]string{}
		if m, ok := s["env"].(map[string]any); ok {
			for k, v := range m {
				env[k] = fmt.Sprint(v)
			}
		}
		cfg, err := meteorcloud.ConfigFromMap(env)
		if err != nil {
			return nil, err
		}
		return map[string]any{"endpoint": cfg.Endpoint, "token_file": nilIfEmpty(cfg.TokenFile), "has_token": cfg.Token != "",
			"timeout": defaultSeconds(cfg.Timeout, 10), "retry_time": defaultSeconds(cfg.RetryTime, 30), "allow_insecure": cfg.AllowInsecure}, nil
	case "whoami":
		me, err := r.client(s.str("client")).Whoami(ctx)
		if err != nil {
			return nil, err
		}
		return map[string]any{"organization_id": me.OrganizationID, "application": me.Application,
			"application_id": me.ApplicationID, "environment": nilIfEmpty(me.Environment), "device_id": nilIfEmpty(me.DeviceID),
			"permissions": map[string]any{"publish": me.Permissions.Publish, "subscribe": me.Permissions.Subscribe,
				"read": me.Permissions.Read, "receive_commands": me.Permissions.ReceiveCommands, "send_commands": me.Permissions.SendCommands}}, nil
	case "publish":
		m := meteorcloud.Message{Data: s["data"], ID: s.str("id"), Time: s.time("time"), Type: s.str("type")}
		if s.has("seq") {
			m.Seq = meteorcloud.Seq(int64(s.num("seq", 0)))
		}
		res, err := r.streams(s).PublishMessage(ctx, s.str("stream"), m)
		if err != nil {
			return nil, err
		}
		return map[string]any{"id": res.ID, "status": res.Status}, nil
	case "publish_many":
		var msgs []meteorcloud.Message
		if gen, ok := s["generate"].(map[string]any); ok {
			base, _ := gen["data"].(map[string]any)
			for i := 0; i < int(gen["count"].(float64)); i++ {
				d := map[string]any{"i": i}
				for k, v := range base {
					d[k] = v
				}
				msgs = append(msgs, meteorcloud.Message{Data: d})
			}
		}
		if items, ok := s["items"].([]any); ok {
			for _, it := range items {
				msgs = append(msgs, meteorcloud.Message{Data: it})
			}
		}
		if list, ok := s["messages"].([]any); ok {
			for _, it := range list {
				ms := step(it.(map[string]any))
				m := meteorcloud.Message{Data: ms["data"], ID: ms.str("id"), Time: ms.time("time"), Type: ms.str("type")}
				if ms.has("seq") {
					m.Seq = meteorcloud.Seq(int64(ms.num("seq", 0)))
				}
				msgs = append(msgs, m)
			}
		}
		results, err := r.streams(s).PublishMany(ctx, s.str("stream"), msgs)
		if err != nil {
			return nil, err
		}
		statuses := map[string]any{}
		list := make([]any, 0, len(results))
		for _, res := range results {
			n, _ := statuses[res.Status].(int)
			statuses[res.Status] = n + 1
			list = append(list, map[string]any{"id": res.ID, "status": res.Status, "error_code": nilIfEmpty(res.ErrorCode)})
		}
		return map[string]any{"count": len(results), "statuses": statuses, "results": list}, nil
	case "query":
		cursor := s.str("cursor")
		if cursor == "$last" {
			cursor = r.lastCursor
		}
		page, err := r.streams(s).Query(ctx, s.str("stream"), meteorcloud.QueryOptions{
			Start: s.time("start"), End: s.time("end"), Limit: int(s.num("limit", 0)), Order: s.str("order"),
			DeviceID: s.str("device_id"), Application: s.str("application"), Where: s.where(), Cursor: cursor})
		if err != nil {
			return nil, err
		}
		r.lastCursor = page.NextCursor
		return map[string]any{"events": events(page.Events), "next_cursor": nilIfEmpty(page.NextCursor)}, nil
	case "query_all":
		var list []meteorcloud.Event
		max := int(s.num("max_events", 0))
		for ev, err := range r.streams(s).QueryAll(ctx, s.str("stream"), meteorcloud.QueryOptions{
			Start: s.time("start"), End: s.time("end"), Limit: int(s.num("page_size", 0)), Order: s.str("order"),
			DeviceID: s.str("device_id"), Application: s.str("application"), Where: s.where()}) {
			if err != nil {
				return nil, err
			}
			list = append(list, ev)
			if max > 0 && len(list) >= max {
				break
			}
		}
		return map[string]any{"events": events(list)}, nil
	case "aggregate":
		buckets, err := r.streams(s).Aggregate(ctx, s.str("stream"), meteorcloud.AggregateOptions{
			Field: s.str("field"), Function: s.str("function"), Bucket: s.str("bucket"), Start: s.time("start"),
			End: s.time("end"), DeviceID: s.str("device_id"), Application: s.str("application"), Where: s.where()})
		if err != nil {
			return nil, err
		}
		list := make([]any, 0, len(buckets))
		for _, b := range buckets {
			var v any
			if b.Value != nil {
				v = *b.Value
			}
			list = append(list, map[string]any{"start": b.Start.UTC().Format("2006-01-02T15:04:05.000Z"), "value": v, "count": b.Count})
		}
		return map[string]any{"buckets": list}, nil
	case "harness":
		body, _ := json.Marshal(map[string]any{"action": s.str("action"), "client": s.str("client"), "content": s.str("content")})
		resp, err := http.Post(r.control+"/action", "application/json", bytes.NewReader(body))
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		raw, _ := io.ReadAll(resp.Body)
		if resp.StatusCode != http.StatusOK {
			return nil, fmt.Errorf("harness action: %s", raw)
		}
		var v any
		_ = json.Unmarshal(raw, &v)
		return v, nil
	case "sleep":
		time.Sleep(time.Duration(s.num("ms", 0)) * time.Millisecond)
		return nil, nil
	case "close":
		if c, ok := r.clients[s.str("client")]; ok {
			c.Close()
			delete(r.clients, s.str("client"))
		}
		return nil, nil
	}
	return r.extraOp(s, outcome)
}

// extraOp handles ops added by later parts of the SDK (live data and commands).
var extraOps = map[string]func(r *runner, s step, outcome map[string]any) (any, error){}

func (r *runner) extraOp(s step, outcome map[string]any) (any, error) {
	if fn, ok := extraOps[s.str("op")]; ok {
		return fn(r, s, outcome)
	}
	panic(unsupported(s.str("op")))
}

func defaultSeconds(d time.Duration, def float64) float64 {
	if d == 0 {
		return def
	}
	return d.Seconds()
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--capabilities" {
		raw, _ := json.Marshal(capabilities)
		fmt.Println(string(raw))
		return
	}
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "usage: conformance-runner --capabilities | <case.json> <result.json>")
		os.Exit(2)
	}
	raw, err := os.ReadFile(os.Args[1])
	if err != nil {
		panic(err)
	}
	var c struct {
		Context struct {
			Control string                `json:"control"`
			Clients map[string]clientSpec `json:"clients"`
		} `json:"context"`
		Steps []step `json:"steps"`
	}
	if err := json.Unmarshal(raw, &c); err != nil {
		panic(err)
	}
	r := &runner{ctx: context.Background(), control: c.Context.Control, specs: c.Context.Clients, clients: map[string]*meteorcloud.Client{}}
	results := r.run(c.Steps)
	for _, cl := range r.clients {
		cl.Close()
	}
	out, _ := json.Marshal(map[string]any{"steps": results})
	if err := os.WriteFile(os.Args[2], out, 0o600); err != nil {
		panic(err)
	}
}
