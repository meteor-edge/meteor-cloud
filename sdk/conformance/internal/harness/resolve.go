package harness

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// TimeFormat is how resolved times are written: RFC 3339, UTC, milliseconds.
const TimeFormat = "2006-01-02T15:04:05.000Z"

var (
	nowRE   = regexp.MustCompile(`^\$now(?:([+-])(\d+)(ms|s|m|h|d))?$`)
	tokenRE = regexp.MustCompile(`^\$token:([a-z0-9_-]+)(?:#(\d+))?$`)
)

// resolver replaces placeholders in a case with concrete values:
//
//	"$now", "$now-10m", "$now+30s"   a time, fixed once per case run
//	"$token:meter", "$token:meter#2" a client's first or n-th token
//	"$endpoint"                      the backend URL
//
// Placeholders are whole JSON strings; text around them is not replaced.
type resolver struct {
	now      time.Time
	tokens   *tokens
	endpoint string
}

func (r *resolver) value(v any) (any, error) {
	switch x := v.(type) {
	case string:
		return r.str(x)
	case map[string]any:
		for k, val := range x {
			out, err := r.value(val)
			if err != nil {
				return nil, err
			}
			x[k] = out
		}
	case []any:
		for i, val := range x {
			out, err := r.value(val)
			if err != nil {
				return nil, err
			}
			x[i] = out
		}
	}
	return v, nil
}

func (r *resolver) str(s string) (any, error) {
	if !strings.HasPrefix(s, "$") || strings.HasPrefix(s, "$$") {
		return s, nil
	}
	if m := nowRE.FindStringSubmatch(s); m != nil {
		t := r.now
		if m[1] != "" {
			n, _ := strconv.Atoi(m[2])
			unit := map[string]time.Duration{"ms": time.Millisecond, "s": time.Second, "m": time.Minute,
				"h": time.Hour, "d": 24 * time.Hour}[m[3]]
			d := time.Duration(n) * unit
			if m[1] == "-" {
				d = -d
			}
			t = t.Add(d)
		}
		return t.UTC().Format(TimeFormat), nil
	}
	if m := tokenRE.FindStringSubmatch(s); m != nil {
		n := 1
		if m[2] != "" {
			n, _ = strconv.Atoi(m[2])
		}
		if r.tokens == nil {
			return nil, fmt.Errorf("%s: this case has no clients", s)
		}
		tok, ok := r.tokens.token(m[1], n)
		if !ok {
			return nil, fmt.Errorf("%s: unknown client or token number", s)
		}
		return tok, nil
	}
	if s == "$endpoint" {
		return r.endpoint, nil
	}
	return s, nil // "$sub" and matcher keys are not placeholders
}

// raw resolves a JSON document.
func (r *resolver) raw(doc json.RawMessage) (any, error) {
	var v any
	if err := json.Unmarshal(doc, &v); err != nil {
		return nil, err
	}
	return r.value(v)
}

// any resolves a value that was decoded already, through a JSON round trip so the
// original is not changed.
func (r *resolver) copy(v any) (any, error) {
	raw, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	return r.raw(raw)
}
