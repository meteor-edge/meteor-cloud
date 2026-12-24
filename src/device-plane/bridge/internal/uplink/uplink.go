// Package uplink sends thing messages to the MeteorCloud data API
// (POST /v1/messages, contracts/data-plane-v1.md) with the device-scoped
// application token the agent mounts and rotates.
package uplink

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
)

// MaxBatch is the data API's limit per request.
const MaxBatch = 500

// Status of one message in a batch.
const (
	Stored    = "stored"
	Accepted  = "accepted"
	Duplicate = "duplicate"
	Rejected  = "rejected"
)

// Result is the data API's answer for one message.
type Result struct {
	Index  int    `json:"index"`
	ID     string `json:"id"`
	Status string `json:"status"`
	Error  *struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	} `json:"error,omitempty"`
}

// Final reports whether the message needs no retry (confirmed or refused for good).
func (r Result) Final() bool {
	switch r.Status {
	case Stored, Accepted, Duplicate, Rejected:
		return true
	}
	return false
}

// RetryError means nothing of the batch may be assumed stored; send it again later.
type RetryError struct {
	After  time.Duration
	Reason string
}

func (e *RetryError) Error() string { return "retry later: " + e.Reason }

// Client talks to one data API.
type Client struct {
	Endpoint  string
	TokenFile string
	Token     string
	HTTP      *http.Client
}

// New builds a client. caFile is optional (a private CA for self-hosted installs).
// Plain http:// is refused for a public address unless allowInsecure, like the SDKs.
func New(endpoint, token, tokenFile, caFile string, timeout time.Duration, allowInsecure bool) (*Client, error) {
	endpoint = strings.TrimRight(strings.TrimSpace(endpoint), "/")
	if endpoint == "" {
		return nil, errors.New("METEORCLOUD_ENDPOINT is not set (the agent sets it for a bound workload)")
	}
	u, err := url.Parse(endpoint)
	if err != nil || u.Host == "" || (u.Scheme != "https" && u.Scheme != "http") {
		return nil, fmt.Errorf("METEORCLOUD_ENDPOINT %q must be an https:// or http:// URL", endpoint)
	}
	if u.Scheme == "http" && !allowInsecure && !localHost(u.Hostname()) {
		return nil, errors.New("METEORCLOUD_ENDPOINT uses http:// to a public address, which would send the token unencrypted. " +
			"Use https://, or set METEORCLOUD_ALLOW_INSECURE=true if you accept that")
	}
	if token == "" && tokenFile == "" {
		return nil, errors.New("no token: METEORCLOUD_TOKEN_FILE is not set")
	}
	tr := http.DefaultTransport.(*http.Transport).Clone()
	if caFile != "" {
		pem, err := os.ReadFile(caFile)
		if err != nil {
			return nil, fmt.Errorf("CA file: %w", err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, errors.New("CA file has no certificates")
		}
		tr.TLSClientConfig = &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}
	}
	if timeout <= 0 {
		timeout = 30 * time.Second
	}
	hc := &http.Client{Transport: tr, Timeout: timeout, CheckRedirect: func(req *http.Request, via []*http.Request) error {
		if len(via) >= 10 {
			return errors.New("stopped after 10 redirects")
		}
		// The token goes along on a same-host redirect: never let one downgrade to plain http.
		if req.URL.Scheme != "https" && !allowInsecure && !localHost(req.URL.Hostname()) {
			return fmt.Errorf("refused a redirect to %s://%s, which would send the token unencrypted", req.URL.Scheme, req.URL.Host)
		}
		return nil
	}}
	return &Client{Endpoint: endpoint, Token: token, TokenFile: tokenFile, HTTP: hc}, nil
}

// Owner is the endpoint in one spelling (scheme and host lowercased, default
// port removed), for telling whose spooled data is whose.
func (c *Client) Owner() string {
	u, err := url.Parse(c.Endpoint)
	if err != nil {
		return c.Endpoint
	}
	host := strings.ToLower(u.Hostname())
	if p := u.Port(); p != "" && !(u.Scheme == "https" && p == "443") && !(u.Scheme == "http" && p == "80") {
		host = net.JoinHostPort(host, p)
	}
	return strings.ToLower(u.Scheme) + "://" + host + strings.TrimRight(u.EscapedPath(), "/")
}

// token is read from the file on every request: the agent replaces the file
// when it rotates the token, and the old one stays valid for a grace period.
// The inline token (METEORCLOUD_TOKEN) is only the fallback while there is no
// usable file.
func (c *Client) token() (string, error) {
	var fileErr error
	if c.TokenFile != "" {
		b, err := os.ReadFile(c.TokenFile)
		switch t := strings.TrimSpace(string(b)); {
		case err != nil:
			fileErr = fmt.Errorf("token file: %w", err)
		case t == "":
			fileErr = errors.New("token file is empty")
		default:
			return t, nil
		}
	}
	if c.Token != "" {
		return c.Token, nil
	}
	return "", fileErr
}

// Send posts one batch (at most MaxBatch messages, each already JSON). It
// returns one result per message, or a *RetryError when the batch as a whole
// must be sent again.
func (c *Client) Send(ctx context.Context, messages []json.RawMessage) ([]Result, error) {
	if len(messages) == 0 {
		return nil, nil
	}
	if len(messages) > MaxBatch {
		return nil, fmt.Errorf("batch of %d messages, the limit is %d", len(messages), MaxBatch)
	}
	body, err := json.Marshal(map[string]any{"messages": messages})
	if err != nil {
		return nil, err
	}
	token, err := c.token()
	if err != nil {
		return nil, &RetryError{After: 10 * time.Second, Reason: err.Error()}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.Endpoint+"/v1/messages", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "meteor-bridge")
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return nil, &RetryError{After: 5 * time.Second, Reason: err.Error()}
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	switch {
	case resp.StatusCode == http.StatusOK:
		var out struct {
			Results []Result `json:"results"`
		}
		if err := json.Unmarshal(raw, &out); err != nil || len(out.Results) != len(messages) {
			return nil, &RetryError{After: 10 * time.Second, Reason: "unexpected answer from the data API"}
		}
		return out.Results, nil
	case resp.StatusCode == http.StatusUnauthorized:
		// The agent may be rotating the token; it is read again on the next try.
		return nil, &RetryError{After: 15 * time.Second, Reason: "token refused (401): " + code(raw)}
	case resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500:
		return nil, &RetryError{After: retryAfter(resp.Header.Get("Retry-After")), Reason: fmt.Sprintf("%d %s", resp.StatusCode, code(raw))}
	case resp.StatusCode == http.StatusBadRequest || resp.StatusCode == http.StatusRequestEntityTooLarge:
		// The request as it is never succeeds (body too large, not JSON). The
		// caller splits it and dead-letters what is still refused alone.
		return nil, &BatchError{Status: resp.StatusCode, Code: code(raw)}
	default:
		// 403 (no publish permission), 404 (wrong endpoint), 408 and others are
		// about setup or the network, not the data: keep it on disk and retry.
		return nil, &RetryError{After: 60 * time.Second, Reason: fmt.Sprintf("%d %s", resp.StatusCode, code(raw))}
	}
}

// BatchError is a refusal of the whole batch that a retry would not change.
type BatchError struct {
	Status int
	Code   string
}

func (e *BatchError) Error() string {
	return fmt.Sprintf("data API refused the batch: %d %s", e.Status, e.Code)
}

func code(raw []byte) string {
	var e struct {
		Error struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	if json.Unmarshal(raw, &e) == nil && e.Error.Code != "" {
		return e.Error.Code
	}
	return ""
}

func retryAfter(h string) time.Duration {
	if s, err := strconv.Atoi(strings.TrimSpace(h)); err == nil && s > 0 && s <= 300 {
		return time.Duration(s) * time.Second
	}
	return 10 * time.Second
}

// localHost reports whether plain http is acceptable: this machine, a private
// network address, or a single-label name such as a container name.
func localHost(host string) bool {
	if host == "localhost" || strings.HasSuffix(host, ".localhost") {
		return true
	}
	addr, err := netip.ParseAddr(host)
	if err != nil {
		return host != "" && !strings.Contains(host, ".")
	}
	addr = addr.Unmap()
	return addr.IsLoopback() || addr.IsPrivate() || addr.IsLinkLocalUnicast()
}
