package harness

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// Recorded is one request (or WebSocket frame) a backend saw.
type Recorded struct {
	Method string
	Path   string
	Query  url.Values
	Header http.Header
	Body   any
	At     time.Time
}

// Token returns the bearer token of the request, if any.
func (r Recorded) Token() string {
	return strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
}

type recorder struct {
	mu         sync.Mutex
	requests   []Recorded
	unexpected []string
}

func (r *recorder) add(rec Recorded) {
	r.mu.Lock()
	r.requests = append(r.requests, rec)
	r.mu.Unlock()
}

func (r *recorder) unexpectedf(format string, args ...any) {
	r.mu.Lock()
	r.unexpected = append(r.unexpected, fmt.Sprintf(format, args...))
	r.mu.Unlock()
}

func (r *recorder) snapshot() ([]Recorded, []string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]Recorded(nil), r.requests...), append([]string(nil), r.unexpected...)
}

// recordHTTP stores the request and gives back a body that can be read again.
func (r *recorder) recordHTTP(req *http.Request) {
	var body any
	if req.Body != nil {
		raw, _ := io.ReadAll(req.Body)
		req.Body = io.NopCloser(bytes.NewReader(raw))
		if len(raw) > 0 {
			if err := json.Unmarshal(raw, &body); err != nil {
				body = string(raw)
			}
		}
	}
	r.add(Recorded{Method: req.Method, Path: req.URL.Path, Query: req.URL.Query(), Header: req.Header.Clone(),
		Body: body, At: time.Now()})
}

// tokens holds the credentials of a case's clients. Each client has a list of
// tokens; rotation moves to the next one. Token values are fixed when the case
// is resolved, so assertions can name them ("$token:meter#2").
type tokens struct {
	mu      sync.Mutex
	dir     string
	values  map[string][]string
	current map[string]int
	files   map[string]string
}

func newTokens(dir string, c *Case) (*tokens, error) {
	t := &tokens{dir: dir, values: map[string][]string{}, current: map[string]int{}, files: map[string]string{}}
	for name, def := range c.Clients {
		for n := 1; n <= 3; n++ {
			t.values[name] = append(t.values[name], fmt.Sprintf("mca_conf_%s_%d", name, n))
		}
		if def.TokenFile {
			path := filepath.Join(dir, "token-"+name)
			t.files[name] = path
			if err := writeAtomic(path, t.values[name][0]+"\n"); err != nil {
				return nil, err
			}
		}
	}
	return t, nil
}

// token returns the n-th token (1-based) of a client.
func (t *tokens) token(client string, n int) (string, bool) {
	t.mu.Lock()
	defer t.mu.Unlock()
	list, ok := t.values[client]
	if !ok || n < 1 || n > len(list) {
		return "", false
	}
	return list[n-1], true
}

func (t *tokens) currentToken(client string) string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.values[client][t.current[client]]
}

// rotate moves the client to its next token and writes it to the token file.
// It returns the old and the new token.
func (t *tokens) rotate(client string) (string, string, error) {
	t.mu.Lock()
	list, ok := t.values[client]
	if !ok {
		t.mu.Unlock()
		return "", "", fmt.Errorf("unknown client %q", client)
	}
	i := t.current[client]
	if i+1 >= len(list) {
		t.mu.Unlock()
		return "", "", fmt.Errorf("client %q has no more tokens", client)
	}
	t.current[client] = i + 1
	path := t.files[client]
	t.mu.Unlock()
	if path != "" {
		if err := writeAtomic(path, list[i+1]+"\n"); err != nil {
			return "", "", err
		}
	}
	return list[i], list[i+1], nil
}

func (t *tokens) file(client string) (string, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	path, ok := t.files[client]
	if !ok {
		return "", fmt.Errorf("client %q has no token file", client)
	}
	return path, nil
}

func writeAtomic(path, content string) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, []byte(content), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// backend is what a case talks to.
type backend interface {
	// URL is the endpoint the SDK uses.
	URL() string
	Requests() ([]Recorded, []string)
	// Action runs a harness action a runner asked for (token rotation and the like).
	Action(name, client, content string) error
	Close()
}

// tokenActions are the actions every backend supports.
func tokenActions(t *tokens, name, client, content string) (bool, error) {
	switch name {
	case "remove_token_file":
		path, err := t.file(client)
		if err != nil {
			return true, err
		}
		return true, os.Remove(path)
	case "restore_token_file":
		path, err := t.file(client)
		if err != nil {
			return true, err
		}
		return true, writeAtomic(path, t.currentToken(client)+"\n")
	case "write_token_file":
		path, err := t.file(client)
		if err != nil {
			return true, err
		}
		return true, writeAtomic(path, content)
	}
	return false, nil
}
