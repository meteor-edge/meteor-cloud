package meteorcloud

import (
	"os"
	"strings"
	"sync"
	"time"
)

// tokenSource supplies the current token. With a token file, the file is read
// again whenever it changes, so a rotated credential is picked up without a
// restart. While the file is missing or empty (a rotation may be replacing it),
// the last token keeps being used.
type tokenSource struct {
	static string
	path   string

	mu       sync.Mutex
	cached   string
	modTime  time.Time
	size     int64
	loadedAt time.Time // when the token last changed
	seen     string
}

func newTokenSource(c Config) *tokenSource {
	if c.Token != "" {
		return &tokenSource{static: c.Token}
	}
	return &tokenSource{path: c.TokenFile}
}

// get returns the current token.
func (t *tokenSource) get() (string, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.getLocked(false)
}

func (t *tokenSource) getLocked(force bool) (string, error) {
	if t.path == "" {
		t.note(t.static)
		return t.static, nil
	}
	info, err := os.Stat(t.path)
	if err == nil && (force || t.cached == "" || !info.ModTime().Equal(t.modTime) || info.Size() != t.size) {
		var raw []byte
		raw, err = os.ReadFile(t.path)
		if err == nil {
			token := strings.TrimSpace(string(raw))
			if token == "" {
				if t.cached != "" {
					return t.cached, nil
				}
				return "", newError(ErrConfiguration, "no_credentials", "Token file "+t.path+" is empty", 0)
			}
			t.cached, t.modTime, t.size = token, info.ModTime(), info.Size()
		}
	}
	if err != nil {
		if t.cached != "" {
			return t.cached, nil
		}
		e := newError(ErrConfiguration, "no_credentials", "Cannot read the token file "+t.path+": "+err.Error(), 0)
		e.Err = err
		return "", e
	}
	t.note(t.cached)
	return t.cached, nil
}

func (t *tokenSource) note(token string) {
	if token != t.seen {
		t.seen, t.loadedAt = token, time.Now()
	}
}

// refresh reads the file again and reports whether the token changed.
func (t *tokenSource) refresh() bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.path == "" {
		return false
	}
	before := t.cached
	token, err := t.getLocked(true)
	return err == nil && token != before
}

// fresh reports whether the token was loaded or changed within d.
func (t *tokenSource) fresh(d time.Duration) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	return !t.loadedAt.IsZero() && time.Since(t.loadedAt) < d
}
