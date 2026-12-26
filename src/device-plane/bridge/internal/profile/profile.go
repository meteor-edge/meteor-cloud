// Package profile maps what a protocol stack publishes on the local broker to
// thing messages. A profile knows one source's topics and payloads; everything
// after it (spool, upload, ids) is the same for every protocol.
//
// Adding a protocol: write a profile (or a generic-json mapping) and add test
// cases under testdata/<profile>/<case>/ (input.jsonl, want.jsonl, optional
// config.json). A recording from a real device is just another case.
package profile

import (
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"

	"meteorcloud/bridge/internal/thing"
)

// Input is one MQTT message from the local broker.
type Input struct {
	Topic    string
	Payload  []byte
	Received time.Time
}

// Profile maps one source.
type Profile interface {
	// Name is the profile name in BRIDGE_PROFILES.
	Name() string
	// Filters are the MQTT topic filters it reads.
	Filters() []string
	// Map turns one message into zero or more thing messages with ids set.
	// An error means the message is broken; it is dead-lettered.
	Map(in Input) ([]thing.Message, error)
}

// Reply is a message a profile sends back on the local broker.
type Reply struct {
	Topic   string
	Payload []byte
}

// Replier is a profile that answers some messages: a source that expects a
// server (a ThingsBoard gateway waits for getSessionLimits) gets the answer
// from the bridge.
type Replier interface {
	Replies(in Input) []Reply
}

// Keeper is a profile that keeps messages of its own until Map can return them.
// Kept is called when what Map returned last is on disk.
type Keeper interface {
	Kept()
}

// Stater is a profile that needs the retained messages of some topics at every
// connect, not only in a new session.
type Stater interface {
	StateTopics() []string
}

// Settings are the profile settings from the environment (BRIDGE_<PROFILE>_<NAME>).
type Settings map[string]string

// Get returns a setting or its default.
func (s Settings) Get(name, def string) string {
	if v := strings.TrimSpace(s[name]); v != "" {
		return v
	}
	return def
}

// Factory builds a profile from its settings.
type Factory func(Settings) (Profile, error)

var registry = map[string]Factory{}

// Register adds a profile. Called from init in each profile file.
func Register(name string, f Factory) { registry[name] = f }

// Names lists the registered profiles.
func Names() []string {
	out := make([]string, 0, len(registry))
	for n := range registry {
		out = append(out, n)
	}
	sort.Strings(out)
	return out
}

// Build returns the named profile.
func Build(name string, s Settings) (Profile, error) {
	f, ok := registry[name]
	if !ok {
		return nil, fmt.Errorf("%w %q (known: %s)", ErrUnknown, name, strings.Join(Names(), ", "))
	}
	return f(s)
}

// Match reports whether an MQTT topic matches a filter (+ and # wildcards).
func Match(filter, topic string) bool {
	f := strings.Split(filter, "/")
	t := strings.Split(topic, "/")
	for i, part := range f {
		if part == "#" {
			return true
		}
		if i >= len(t) {
			return false
		}
		if part != "+" && part != t[i] {
			return false
		}
	}
	return len(f) == len(t)
}

// ValidFilter checks an MQTT topic filter: not empty, "+" and "#" only as whole
// levels, "#" only last. A broker refuses a bad filter and with it the whole
// subscription, so this is checked at startup.
func ValidFilter(filter string) error {
	if filter == "" || len(filter) > 1024 || strings.ContainsRune(filter, 0) {
		return fmt.Errorf("topic filter %q is not valid", filter)
	}
	parts := strings.Split(filter, "/")
	for i, part := range parts {
		if strings.ContainsAny(part, "+#") && len(part) != 1 {
			return fmt.Errorf("topic filter %q: + and # must be a whole level", filter)
		}
		if part == "#" && i != len(parts)-1 {
			return fmt.Errorf("topic filter %q: # must be the last level", filter)
		}
	}
	return nil
}

// ErrUnknown: no profile of that name in this build of the bridge.
var ErrUnknown = errors.New("unknown profile")

// ErrIgnored marks a message a profile reads but does not forward (its own stats, echoes).
var ErrIgnored = errors.New("ignored")

// PartialError is returned with the messages that could be mapped when some
// readings of a payload could not: the good ones are kept, the rest reported.
type PartialError struct{ Problems []string }

func (e *PartialError) Error() string { return strings.Join(e.Problems, "; ") }

// lookup reads a dotted path ("data.temp") from decoded JSON.
func lookup(v any, path string) (any, bool) {
	if path == "" || path == "." {
		return v, true
	}
	for _, part := range strings.Split(path, ".") {
		m, ok := v.(map[string]any)
		if !ok {
			return nil, false
		}
		v, ok = m[part]
		if !ok {
			return nil, false
		}
	}
	return v, true
}

// parseTime reads a time in the given format: rfc3339, unix_ms or unix_s.
func parseTime(v any, format string) (time.Time, bool) {
	switch format {
	case "", "rfc3339":
		s, ok := v.(string)
		if !ok {
			return time.Time{}, false
		}
		t, err := time.Parse(time.RFC3339Nano, s)
		return t, err == nil
	case "unix_ms", "unix_s":
		f, ok := v.(float64)
		if !ok || f <= 0 {
			return time.Time{}, false
		}
		if format == "unix_s" {
			return time.Unix(0, int64(f*1e9)).UTC(), true
		}
		return time.UnixMilli(int64(f)).UTC(), true
	}
	return time.Time{}, false
}

// scalars keeps the values the cloud can chart or test in rules: numbers,
// booleans, strings and small nested objects of those. Lists are dropped.
func scalars(in map[string]any) map[string]any {
	out := make(map[string]any, len(in))
	for k, v := range in {
		switch x := v.(type) {
		case float64, bool, string:
			out[k] = x
		case map[string]any:
			if nested := scalars(x); len(nested) > 0 {
				out[k] = nested
			}
		}
	}
	return out
}
