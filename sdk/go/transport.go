package meteorcloud

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"io"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"time"
)

// Version of the SDK, sent in the User-Agent.
const Version = "0.1.0"

const userAgent = "meteorcloud-go/" + Version

// A token that was just issued or rotated may take a few seconds to reach the
// data plane, so a 401 shortly after a token was loaded is retried for a while
// instead of failing at once.
const (
	freshTokenWindow = 60 * time.Second
	freshTokenGrace  = 15 * time.Second
	maxRetryAfter    = 30 * time.Second
)

// transport sends requests with the token, retries what is safe to retry and
// maps error answers to SDK errors.
type transport struct {
	cfg    Config
	tokens *tokenSource
	client *http.Client
	log    *slog.Logger
	// sleep waits between attempts; tests replace it.
	sleep func(ctx context.Context, d time.Duration) error
}

func newTransport(cfg Config, tokens *tokenSource, hc *http.Client, log *slog.Logger) (*transport, error) {
	if hc == nil {
		tlsConfig, err := tlsConfigFor(cfg)
		if err != nil {
			return nil, err
		}
		base := http.DefaultTransport.(*http.Transport).Clone()
		base.TLSClientConfig = tlsConfig
		hc = &http.Client{Transport: base, Timeout: cfg.Timeout}
	}
	return &transport{cfg: cfg, tokens: tokens, client: hc, log: log, sleep: sleepCtx}, nil
}

func tlsConfigFor(cfg Config) (*tls.Config, error) {
	if cfg.CAFile == "" {
		return nil, nil
	}
	pem, err := os.ReadFile(cfg.CAFile)
	if err != nil {
		return nil, &Error{Kind: ErrConfiguration, Code: "bad_ca_file", Message: "Cannot read METEORCLOUD_CA_FILE: " + err.Error(), Err: err}
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(pem) {
		return nil, newError(ErrConfiguration, "bad_ca_file", "METEORCLOUD_CA_FILE holds no PEM certificate", 0)
	}
	return &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}, nil
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// backoff is exponential backoff with full jitter.
func backoff(attempt int) time.Duration {
	limit := 0.2 * float64(uint(1)<<min(attempt, 16))
	if limit > 5 {
		limit = 5
	}
	return time.Duration(rand.Float64() * limit * float64(time.Second))
}

var retryStatus = map[int]bool{429: true, 502: true, 503: true, 504: true}

// request sends one call, retrying what is safe to retry. Every call the SDK
// makes is idempotent (messages carry ids, commands an idempotency key), so
// network errors, overload and rate limits are retried until RetryTime runs out.
// out, when not nil, receives the decoded JSON answer.
func (t *transport) request(ctx context.Context, method, path string, query url.Values, body, out any) error {
	var payload []byte
	if body != nil {
		var err error
		if payload, err = json.Marshal(body); err != nil {
			return &Error{Kind: ErrValidation, Code: "invalid_payload", Message: "Cannot encode the request: " + err.Error(), Err: err}
		}
	}
	target := t.cfg.Endpoint + path
	if len(query) > 0 {
		target += "?" + query.Encode()
	}
	deadline := time.Now().Add(t.cfg.RetryTime)
	var authDeadline time.Time
	for attempt := 0; ; attempt++ {
		delay := backoff(attempt)
		last, status, retryAfter, err := t.once(ctx, method, target, payload, out)
		if err != nil {
			return err // the caller's context ended, or the answer was fine
		}
		if last == nil {
			return nil
		}
		switch {
		case status == 0:
			// network error: retry
		case status == http.StatusUnauthorized:
			changed := t.tokens.refresh()
			now := time.Now()
			if authDeadline.IsZero() {
				authDeadline = now.Add(freshTokenGrace)
			}
			if !(changed || t.tokens.fresh(freshTokenWindow)) || !now.Before(authDeadline) {
				return last
			}
			delay = max(delay, time.Second)
		case !retryStatus[status]:
			return last
		default:
			if retryAfter > 0 {
				delay = max(delay, min(retryAfter, maxRetryAfter))
			}
		}
		if !time.Now().Add(delay).Before(deadline) {
			return last
		}
		t.log.LogAttrs(ctx, slog.LevelWarn, "meteorcloud: request failed, retrying",
			slog.String("path", path), slog.Int("attempt", attempt+1), slog.String("error", last.Code))
		if err := t.sleep(ctx, delay); err != nil {
			return err
		}
	}
}

// once sends one attempt. It returns the SDK error of a failed attempt with the
// HTTP status (0 for a network error) and Retry-After, or err when the call must
// end now (the context ended).
func (t *transport) once(ctx context.Context, method, target string, payload []byte, out any) (*Error, int, time.Duration, error) {
	token, err := t.tokens.get()
	if err != nil {
		return nil, 0, 0, err
	}
	var reader io.Reader
	if payload != nil {
		reader = bytes.NewReader(payload)
	}
	req, err := http.NewRequestWithContext(ctx, method, target, reader)
	if err != nil {
		return nil, 0, 0, &Error{Kind: ErrConfiguration, Code: "bad_endpoint", Message: err.Error(), Err: err}
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("User-Agent", userAgent)
	req.Header.Set("Accept", "application/json")
	if payload != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := t.client.Do(req)
	if err != nil {
		if ctx.Err() != nil {
			return nil, 0, 0, ctx.Err()
		}
		return &Error{Kind: ErrUnavailable, Code: "unreachable", Message: "Cannot reach MeteorCloud: " + err.Error(), Err: err}, 0, 0, nil
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 64<<20))
	if err != nil {
		if ctx.Err() != nil {
			return nil, 0, 0, ctx.Err()
		}
		return &Error{Kind: ErrUnavailable, Code: "unreachable", Message: "Answer cut off: " + err.Error(), Err: err}, 0, 0, nil
	}
	if resp.StatusCode < 300 {
		if out != nil && len(raw) > 0 {
			if err := json.Unmarshal(raw, out); err != nil {
				return nil, 0, 0, &Error{Kind: ErrUnavailable, Code: "bad_response", Status: resp.StatusCode,
					Message: "MeteorCloud sent an answer the SDK cannot read: " + err.Error(), Err: err}
			}
		}
		return nil, resp.StatusCode, 0, nil
	}
	var body struct {
		Error struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	_ = json.Unmarshal(raw, &body)
	var retryAfter time.Duration
	if secs, err := strconv.Atoi(resp.Header.Get("Retry-After")); err == nil && secs >= 0 {
		retryAfter = time.Duration(secs) * time.Second
	}
	return errorFromResponse(resp.StatusCode, body.Error.Code, body.Error.Message), resp.StatusCode, retryAfter, nil
}
