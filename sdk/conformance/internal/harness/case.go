// Package harness runs the shared SDK conformance cases.
//
// A case is a JSON file (sdk/conformance/cases). The harness starts a backend for
// it (a scripted fake server, or the real data plane behind a recording proxy),
// resolves the case's placeholders, and starts the SDK's runner with the resolved
// case. The runner only drives its SDK and writes what each step returned. The
// harness then compares those outcomes with the case's expectations and checks
// the requests the backend saw. All comparison logic lives here, once, so every
// SDK is judged by the same rules.
package harness

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// Case is one conformance scenario.
type Case struct {
	Name        string `json:"name"`
	Description string `json:"description"`
	// Server is "fake" (scripted, for failures that are hard to cause) or "real"
	// (the data plane binary with in-memory storage).
	Server string `json:"server"`
	// Requires lists runner capabilities the case needs, e.g. "live".
	Requires []string             `json:"requires,omitempty"`
	Apps     []App                `json:"apps,omitempty"`
	Clients  map[string]ClientDef `json:"clients,omitempty"`
	Fake     *FakeScript          `json:"fake,omitempty"`
	Steps    []json.RawMessage    `json:"steps"`
	Requests []RequestAssertion   `json:"requests,omitempty"`

	path string
}

// App is an application in the real server's policy snapshot.
type App struct {
	Slug            string   `json:"slug"`
	Org             string   `json:"org,omitempty"` // "other" for a second organization
	Publish         []string `json:"publish,omitempty"`
	Subscribe       []string `json:"subscribe,omitempty"`
	Read            []string `json:"read,omitempty"`
	ReceiveCommands bool     `json:"receive_commands,omitempty"`
	SendCommands    []string `json:"send_commands,omitempty"`
}

// ClientDef describes one SDK client a case uses.
type ClientDef struct {
	App         string  `json:"app"`
	DeviceID    string  `json:"device_id,omitempty"`
	Environment string  `json:"environment,omitempty"`
	TokenFile   bool    `json:"token_file,omitempty"`
	RetryTime   float64 `json:"retry_time,omitempty"`
	Timeout     float64 `json:"timeout,omitempty"`
	Buffer      int     `json:"buffer,omitempty"`
	// PollInterval is for SDKs that receive commands by polling (seconds).
	PollInterval float64 `json:"poll_interval,omitempty"`
}

// FakeScript is what the fake server answers.
type FakeScript struct {
	HTTP []Rule       `json:"http,omitempty"`
	WS   [][]WSAction `json:"ws,omitempty"`
}

// Rule answers matching HTTP requests. Rules are tried in order; a rule with Times
// is used that many times and then skipped.
type Rule struct {
	Method  string            `json:"method"`
	Path    string            `json:"path"`
	Query   map[string]string `json:"query,omitempty"`
	Times   int               `json:"times,omitempty"`
	Status  int               `json:"status,omitempty"`
	Headers map[string]string `json:"headers,omitempty"`
	Body    json.RawMessage   `json:"body,omitempty"`
	// Publish answers POST /v1/messages with one result per message, all with this status.
	Publish string `json:"publish,omitempty"`
	// Drop closes the connection without an answer (a network error for the client).
	Drop bool `json:"drop,omitempty"`
	// DelayMS waits before answering.
	DelayMS int `json:"delay_ms,omitempty"`
}

// WSAction is one step of the fake server's script for one WebSocket connection.
type WSAction struct {
	Send        json.RawMessage `json:"send,omitempty"`
	Await       string          `json:"await,omitempty"` // a client op, e.g. "subscribe"
	Reply       string          `json:"reply,omitempty"` // "subscribed" after an await
	SleepMS     int             `json:"sleep_ms,omitempty"`
	Close       int             `json:"close,omitempty"`
	Reason      string          `json:"reason,omitempty"`
	RotateToken string          `json:"rotate_token,omitempty"`
	Refuse      int             `json:"refuse,omitempty"` // answer the upgrade with this HTTP status
}

// RequestAssertion checks the requests the backend saw. It selects requests by
// method and path ("*" at the end matches a prefix; method "WS" selects the
// frames the client sent on the WebSocket) and applies every check that is set.
type RequestAssertion struct {
	Method string `json:"method"`
	Path   string `json:"path"`
	// Count bounds the number of selected requests.
	Count *Bounds `json:"count,omitempty"`
	// Bodies: "equals" (one matcher per request) or "subsequence" (in order, gaps allowed).
	Bodies *BodyCheck `json:"bodies,omitempty"`
	// Queries: one query-parameter matcher per request, in order (subset).
	Queries []map[string]any `json:"queries"`
	// SameMessageIDs: every selected POST /v1/messages carried the same message ids.
	SameMessageIDs bool `json:"same_message_ids,omitempty"`
	// MessageIDPattern: every message id matches this regular expression.
	MessageIDPattern string `json:"message_id_pattern,omitempty"`
	// BatchSizes: number of messages in each selected request.
	BatchSizes []int `json:"batch_sizes"`
	// Gap: time between two selected requests (indexes) in milliseconds.
	Gap *GapCheck `json:"gap,omitempty"`
	// Tokens: the distinct bearer tokens, in the order they first appeared.
	Tokens []string `json:"tokens"`
	// Header: a header every selected request carries, matched by a regular expression.
	Header *HeaderCheck `json:"header,omitempty"`
}

type Bounds struct {
	Min *int `json:"min,omitempty"`
	Max *int `json:"max,omitempty"`
}

type BodyCheck struct {
	Equals      []any `json:"equals"`
	Subsequence []any `json:"subsequence"`
}

type GapCheck struct {
	Between [2]int `json:"between"`
	MinMS   int    `json:"min_ms,omitempty"`
	MaxMS   int    `json:"max_ms,omitempty"`
}

type HeaderCheck struct {
	Name    string `json:"name"`
	Pattern string `json:"pattern"`
}

// LoadCases reads every *.json file in dir, sorted by name.
func LoadCases(dir string) ([]*Case, error) {
	paths, err := filepath.Glob(filepath.Join(dir, "*.json"))
	if err != nil {
		return nil, err
	}
	sort.Strings(paths)
	var cases []*Case
	seen := map[string]string{}
	for _, p := range paths {
		c, err := LoadCase(p)
		if err != nil {
			return nil, err
		}
		if other, dup := seen[c.Name]; dup {
			return nil, fmt.Errorf("case name %q used by %s and %s", c.Name, other, p)
		}
		seen[c.Name] = p
		cases = append(cases, c)
	}
	return cases, nil
}

// LoadCase reads and checks one case file.
func LoadCase(path string) (*Case, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var c Case
	dec := json.NewDecoder(strings.NewReader(string(raw)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&c); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	c.path = path
	if c.Name == "" {
		c.Name = strings.TrimSuffix(filepath.Base(path), ".json")
	}
	switch c.Server {
	case "fake", "real", "none":
	default:
		return nil, fmt.Errorf("%s: server must be fake, real or none, not %q", path, c.Server)
	}
	if c.Server == "real" && c.Fake != nil {
		return nil, fmt.Errorf("%s: a real-server case cannot have a fake script", path)
	}
	for name, cl := range c.Clients {
		if c.Server == "real" && !c.hasApp(cl.App) {
			return nil, fmt.Errorf("%s: client %q uses unknown app %q", path, name, cl.App)
		}
	}
	if len(c.Steps) == 0 {
		return nil, fmt.Errorf("%s: no steps", path)
	}
	for i, a := range c.Requests {
		if a.Gap != nil && (a.Gap.Between[0] < 0 || a.Gap.Between[1] < 0) {
			return nil, fmt.Errorf("%s: requests[%d].gap.between needs indexes >= 0", path, i)
		}
	}
	return &c, nil
}

func (c *Case) hasApp(slug string) bool {
	for _, a := range c.Apps {
		if a.Slug == slug {
			return true
		}
	}
	return false
}
