package harness

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// Options for running cases.
type Options struct {
	// Runner is the SDK runner command; the harness appends its arguments.
	Runner []string
	// DataPlane is the data plane binary, needed by real-server cases.
	DataPlane string
	// Timeout per case.
	Timeout time.Duration
	// Keep the work directory of failed cases.
	KeepFailed bool
}

// Result of one case.
type Result struct {
	Case     string
	Skipped  string
	Problems []string
	Duration time.Duration
	Output   string
}

func (r Result) Passed() bool { return r.Skipped == "" && len(r.Problems) == 0 }

// Capabilities asks the runner what it supports.
func Capabilities(ctx context.Context, runner []string) (map[string]bool, error) {
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, runner[0], append(runner[1:], "--capabilities")...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		return nil, fmt.Errorf("runner --capabilities: %w: %s", err, stderr.String())
	}
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	var list []string
	if err := json.Unmarshal([]byte(lines[len(lines)-1]), &list); err != nil {
		return nil, fmt.Errorf("runner --capabilities must print a JSON list: %w", err)
	}
	caps := map[string]bool{}
	for _, c := range list {
		caps[c] = true
	}
	return caps, nil
}

// Run runs one case with the runner.
func Run(ctx context.Context, c *Case, caps map[string]bool, opts Options) (res Result) {
	start := time.Now()
	res = Result{Case: c.Name}
	for _, need := range c.Requires {
		if !caps[need] {
			res.Skipped = "runner lacks capability " + need
			return res
		}
	}
	if c.Server == "real" && opts.DataPlane == "" {
		res.Skipped = "no data plane binary"
		return res
	}
	dir, err := os.MkdirTemp("", "conformance-"+c.Name+"-")
	if err != nil {
		res.Problems = append(res.Problems, err.Error())
		return res
	}
	defer func() {
		if res.Passed() || !opts.KeepFailed {
			os.RemoveAll(dir)
		} else {
			res.Problems = append(res.Problems, "work directory kept: "+dir)
		}
	}()
	problems, output := run(ctx, c, caps, opts, dir)
	res.Problems, res.Output = problems, output
	res.Duration = time.Since(start)
	return res
}

func run(ctx context.Context, c *Case, caps map[string]bool, opts Options, dir string) ([]string, string) {
	// The time limit covers the whole case, data plane start included.
	timeout := opts.Timeout
	if timeout == 0 {
		timeout = 2 * time.Minute
	}
	rctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	tok, err := newTokens(dir, c)
	if err != nil {
		return []string{err.Error()}, ""
	}
	var be backend
	var logs func() string
	switch c.Server {
	case "fake":
		be = newFakeServer(c.Fake, tok)
	case "real":
		rs, err := newRealServer(rctx, opts.DataPlane, dir, c, tok)
		if err != nil {
			return []string{err.Error()}, ""
		}
		be, logs = rs, rs.Log
	}
	if be != nil {
		defer be.Close()
	}
	endpoint := ""
	if be != nil {
		endpoint = be.URL()
	}
	control := httptest.NewServer(controlHandler(be))
	defer control.Close()

	r := &resolver{now: time.Now().UTC(), tokens: tok, endpoint: endpoint}
	steps := make([]any, len(c.Steps))
	for i, raw := range c.Steps {
		if steps[i], err = r.raw(raw); err != nil {
			return []string{fmt.Sprintf("steps[%d]: %v", i, err)}, ""
		}
	}
	clients := map[string]any{}
	for name, def := range c.Clients {
		cl := map[string]any{"endpoint": endpoint, "retry_time": orDefault(def.RetryTime, 5), "timeout": orDefault(def.Timeout, 5)}
		if def.TokenFile {
			cl["token_file"], _ = tok.file(name)
		} else {
			cl["token"] = tok.currentToken(name)
		}
		if def.Buffer > 0 {
			cl["buffer"] = def.Buffer
		}
		if def.PollInterval > 0 {
			cl["poll_interval"] = def.PollInterval
		}
		clients[name] = cl
	}
	forRunner := map[string]any{
		"name":    c.Name,
		"context": map[string]any{"endpoint": endpoint, "control": control.URL, "clients": clients},
		"steps":   stripExpect(steps),
	}
	casePath, resultPath := filepath.Join(dir, "case.json"), filepath.Join(dir, "result.json")
	raw, _ := json.MarshalIndent(forRunner, "", "  ")
	if err := os.WriteFile(casePath, raw, 0o600); err != nil {
		return []string{err.Error()}, ""
	}

	cmd := exec.CommandContext(rctx, opts.Runner[0], append(opts.Runner[1:], casePath, resultPath)...)
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	cmd.WaitDelay = 5 * time.Second
	runErr := cmd.Run()
	output := out.String()
	if logs != nil {
		output += "\n--- data plane log ---\n" + logs()
	}
	if errors.Is(rctx.Err(), context.DeadlineExceeded) {
		return []string{fmt.Sprintf("runner did not finish within %s", timeout)}, output
	}
	if runErr != nil {
		return []string{fmt.Sprintf("runner failed: %v", runErr)}, output
	}
	var result struct {
		Steps []map[string]any `json:"steps"`
	}
	rawResult, err := os.ReadFile(resultPath)
	if err != nil {
		return []string{"runner wrote no result: " + err.Error()}, output
	}
	if err := json.Unmarshal(rawResult, &result); err != nil {
		return []string{"runner result is not JSON: " + err.Error()}, output
	}

	var problems []string
	compareSteps("steps", steps, result.Steps, &problems)
	if be != nil {
		requests, unexpected := be.Requests()
		for _, u := range unexpected {
			problems = append(problems, "unexpected request: "+u)
		}
		for i, a := range c.Requests {
			resolved, err := r.copy(a)
			if err != nil {
				problems = append(problems, fmt.Sprintf("requests[%d]: %v", i, err))
				continue
			}
			var ra RequestAssertion
			rawA, _ := json.Marshal(resolved)
			_ = json.Unmarshal(rawA, &ra)
			for _, p := range checkRequests(ra, requests) {
				problems = append(problems, fmt.Sprintf("requests[%d] %s %s: %s", i, a.Method, a.Path, p))
			}
		}
	}
	return problems, output
}

func orDefault(v, d float64) float64 {
	if v == 0 {
		return d
	}
	return v
}

// stripExpect removes expectations so a runner only sees what to do.
func stripExpect(steps []any) []any {
	out := make([]any, len(steps))
	for i, s := range steps {
		m, ok := s.(map[string]any)
		if !ok {
			out[i] = s
			continue
		}
		cp := map[string]any{}
		for k, v := range m {
			switch k {
			case "expect", "comment":
			case "during":
				list, _ := v.([]any)
				cp[k] = stripExpect(list)
			default:
				cp[k] = v
			}
		}
		out[i] = cp
	}
	return out
}

func compareSteps(path string, steps []any, outcomes []map[string]any, problems *[]string) {
	if len(outcomes) != len(steps) {
		*problems = append(*problems, fmt.Sprintf("%s: runner reported %d outcomes for %d steps", path, len(outcomes), len(steps)))
		return
	}
	for i, s := range steps {
		step, _ := s.(map[string]any)
		out := outcomes[i]
		label := fmt.Sprintf("%s[%d] %v", path, i, step["op"])
		expect, _ := step["expect"].(map[string]any)
		gotErr, _ := out["error"].(map[string]any)
		wantErr, wantsErr := expect["error"]
		switch {
		case wantsErr && gotErr == nil:
			*problems = append(*problems, fmt.Sprintf("%s: want error %s, got value %s", label, short(wantErr), short(out["value"])))
		case !wantsErr && gotErr != nil:
			*problems = append(*problems, fmt.Sprintf("%s: unexpected error %s", label, short(gotErr)))
		case wantsErr:
			for _, d := range Match(wantErr, any(gotErr)) {
				*problems = append(*problems, label+": error"+strings.TrimPrefix(d, "$"))
			}
		}
		if want, ok := expect["value"]; ok && gotErr == nil {
			for _, d := range Match(want, out["value"]) {
				*problems = append(*problems, label+": value"+strings.TrimPrefix(d, "$"))
			}
		}
		if want, ok := expect["elapsed_ms"]; ok {
			for _, d := range Match(want, out["elapsed_ms"]) {
				*problems = append(*problems, label+": elapsed_ms"+strings.TrimPrefix(d, "$"))
			}
		}
		if during, ok := step["during"].([]any); ok {
			var nested []map[string]any
			if list, ok := out["during"].([]any); ok {
				for _, n := range list {
					m, _ := n.(map[string]any)
					nested = append(nested, m)
				}
			}
			compareSteps(label+".during", during, nested, problems)
		}
	}
}

func checkRequests(a RequestAssertion, all []Recorded) []string {
	var sel []Recorded
	for _, r := range all {
		if strings.EqualFold(r.Method, a.Method) && pathMatches(a.Path, r.Path) {
			sel = append(sel, r)
		}
	}
	var problems []string
	failf := func(format string, args ...any) { problems = append(problems, fmt.Sprintf(format, args...)) }
	if a.Count != nil {
		if a.Count.Min != nil && len(sel) < *a.Count.Min {
			failf("want at least %d requests, got %d", *a.Count.Min, len(sel))
		}
		if a.Count.Max != nil && len(sel) > *a.Count.Max {
			failf("want at most %d requests, got %d", *a.Count.Max, len(sel))
		}
	}
	bodies := make([]any, len(sel))
	for i, r := range sel {
		bodies[i] = r.Body
	}
	if a.Bodies != nil {
		if a.Bodies.Equals != nil {
			for _, d := range Match(a.Bodies.Equals, any(bodies)) {
				failf("bodies%s", strings.TrimPrefix(d, "$"))
			}
		}
		if a.Bodies.Subsequence != nil {
			if ok, at := MatchSubsequence(a.Bodies.Subsequence, bodies); !ok {
				failf("bodies: no match for subsequence element %d %s in %s", at, short(a.Bodies.Subsequence[at]), short(bodies))
			}
		}
	}
	if a.Queries != nil {
		if len(a.Queries) > len(sel) {
			failf("want %d requests for query checks, got %d", len(a.Queries), len(sel))
		} else {
			for i, want := range a.Queries {
				got := map[string]any{}
				for k, v := range sel[i].Query {
					got[k] = v[0]
				}
				for _, d := range Match(any(want), any(got)) {
					failf("request %d query%s", i, strings.TrimPrefix(d, "$"))
				}
			}
		}
	}
	ids := func(r Recorded) []string {
		var out []string
		body, _ := r.Body.(map[string]any)
		msgs, _ := body["messages"].([]any)
		for _, m := range msgs {
			mm, _ := m.(map[string]any)
			id, _ := mm["id"].(string)
			out = append(out, id)
		}
		return out
	}
	if a.SameMessageIDs {
		if len(sel) < 2 {
			failf("same_message_ids needs at least 2 requests, got %d", len(sel))
		} else {
			first := strings.Join(ids(sel[0]), ",")
			for i, r := range sel[1:] {
				if got := strings.Join(ids(r), ","); got != first {
					failf("request %d carried ids %s, the first carried %s", i+1, got, first)
				}
			}
		}
	}
	if a.MessageIDPattern != "" {
		re, err := regexp.Compile(a.MessageIDPattern)
		if err != nil {
			failf("bad message_id_pattern: %v", err)
		} else {
			for i, r := range sel {
				list := ids(r)
				if len(list) == 0 {
					failf("request %d carried no message ids", i)
				}
				for _, id := range list {
					if !re.MatchString(id) {
						failf("request %d: message id %q does not match %s", i, id, a.MessageIDPattern)
						break // one example per request is enough
					}
				}
			}
		}
	}
	if a.BatchSizes != nil {
		got := make([]int, len(sel))
		for i, r := range sel {
			got[i] = len(ids(r))
		}
		if fmt.Sprint(got) != fmt.Sprint(a.BatchSizes) {
			failf("want batch sizes %v, got %v", a.BatchSizes, got)
		}
	}
	if a.Gap != nil {
		i, j := a.Gap.Between[0], a.Gap.Between[1]
		if i < 0 || j < 0 || i >= len(sel) || j >= len(sel) {
			failf("gap needs requests %d and %d, got %d requests", i, j, len(sel))
		} else {
			gap := sel[j].At.Sub(sel[i].At).Milliseconds()
			if a.Gap.MinMS > 0 && gap < int64(a.Gap.MinMS) {
				failf("want at least %d ms between requests %d and %d, got %d", a.Gap.MinMS, i, j, gap)
			}
			if a.Gap.MaxMS > 0 && gap > int64(a.Gap.MaxMS) {
				failf("want at most %d ms between requests %d and %d, got %d", a.Gap.MaxMS, i, j, gap)
			}
		}
	}
	if a.Tokens != nil {
		var seen []string
		for _, r := range sel {
			t := r.Token()
			if t == "" {
				continue
			}
			if len(seen) == 0 || !contains(seen, t) {
				seen = append(seen, t)
			}
		}
		if fmt.Sprint(seen) != fmt.Sprint(a.Tokens) {
			failf("want tokens %v in this order, got %v", a.Tokens, seen)
		}
	}
	if a.Header != nil {
		re, err := regexp.Compile(a.Header.Pattern)
		if err != nil {
			failf("bad header pattern: %v", err)
		} else {
			if len(sel) == 0 {
				failf("no requests to check header %s on", a.Header.Name)
			}
			for i, r := range sel {
				if v := r.Header.Get(a.Header.Name); !re.MatchString(v) {
					failf("request %d: header %s = %q does not match %s", i, a.Header.Name, v, a.Header.Pattern)
				}
			}
		}
	}
	return problems
}

func contains(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}

func controlHandler(be backend) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/action" || r.Method != http.MethodPost {
			http.NotFound(w, r)
			return
		}
		var body struct {
			Action  string `json:"action"`
			Client  string `json:"client"`
			Content string `json:"content"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"error": err.Error()})
			return
		}
		if be == nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"error": "this case has no server"})
			return
		}
		if err := be.Action(body.Action, body.Client, body.Content); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"ok": true})
	})
}
