// Package meteorcloud is the MeteorCloud SDK for Go: publish, query and
// aggregate application data, subscribe to live data and exchange commands.
//
//	c, err := meteorcloud.FromEnv()
//	if err != nil { ... }
//	defer c.Close()
//	_, err = c.Telemetry.Publish(ctx, "heating.metrics", map[string]any{"temperature_c": 21.5})
//
// It speaks the data plane protocol v1 (contracts/data-plane-v1.md) over HTTPS
// and one WebSocket, the same way as the Python, TypeScript and C++ SDKs.
package meteorcloud

import (
	"context"
	"log/slog"
	"net/http"
	"sync"
)

// Option changes how [New] builds a client.
type Option func(*options)

type options struct {
	httpClient *http.Client
	logger     *slog.Logger
}

// WithHTTPClient sets the HTTP client for API calls (tests, proxies). Its
// Timeout should be set; Config.Timeout is not applied to it.
func WithHTTPClient(hc *http.Client) Option { return func(o *options) { o.httpClient = hc } }

// WithLogger sets the logger for retries and reconnects (default slog.Default()).
func WithLogger(l *slog.Logger) Option { return func(o *options) { o.logger = l } }

// Client is a MeteorCloud client. It is safe for concurrent use.
type Client struct {
	cfg    Config
	http   *transport
	tokens *tokenSource
	log    *slog.Logger

	// Telemetry, Events and Inference publish, query and subscribe to the three
	// kinds of data. They behave the same and keep the kinds apart.
	Telemetry *Streams
	Events    *Streams
	Inference *Streams

	mu     sync.Mutex
	closed bool
}

// FromEnv creates a client from the METEORCLOUD_* environment variables.
func FromEnv(opts ...Option) (*Client, error) {
	cfg, err := ConfigFromEnv()
	if err != nil {
		return nil, err
	}
	return New(cfg, opts...)
}

// New creates a client. It does not contact MeteorCloud.
func New(cfg Config, opts ...Option) (*Client, error) {
	if err := cfg.normalize(); err != nil {
		return nil, err
	}
	o := options{logger: slog.Default()}
	for _, opt := range opts {
		opt(&o)
	}
	tokens := newTokenSource(cfg)
	tr, err := newTransport(cfg, tokens, o.httpClient, o.logger)
	if err != nil {
		return nil, err
	}
	c := &Client{cfg: cfg, http: tr, tokens: tokens, log: o.logger}
	c.Telemetry = &Streams{c: c, kind: "telemetry"}
	c.Events = &Streams{c: c, kind: "event"}
	c.Inference = &Streams{c: c, kind: "inference"}
	return c, nil
}

// Config returns the client's settings after defaults were applied.
func (c *Client) Config() Config { return c.cfg }

// Whoami returns the identity and permissions MeteorCloud sees for the token.
func (c *Client) Whoami(ctx context.Context) (*Identity, error) {
	if err := c.checkOpen(); err != nil {
		return nil, err
	}
	var id Identity
	if err := c.http.request(ctx, http.MethodGet, "/v1/whoami", nil, nil, &id); err != nil {
		return nil, err
	}
	return &id, nil
}

func (c *Client) checkOpen() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return newError(ErrClosed, "closed", "The client is closed", 0)
	}
	return nil
}

// Close releases the client's connections. Calls after Close return ErrClosed.
func (c *Client) Close() error {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return nil
	}
	c.closed = true
	c.mu.Unlock()
	c.http.client.CloseIdleConnections()
	return nil
}
