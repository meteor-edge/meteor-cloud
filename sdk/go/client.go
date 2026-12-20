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
	"time"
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
	// Commands sends commands and handles the ones sent to this application.
	Commands *Commands

	live *live

	mu      sync.Mutex
	closing bool // Close was called
	closed  bool // calls are refused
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
	c.Commands = newCommands(c)
	c.live = newLive(c)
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

// Connected reports whether the live connection (subscriptions and commands) is up.
func (c *Client) Connected() bool { return c.live.isConnected() }

// Start opens the live connection and starts handling commands registered with
// Commands.Handle, without blocking. Subscribe starts the connection by itself.
func (c *Client) Start() error {
	if err := c.checkOpen(); err != nil {
		return err
	}
	return c.live.start()
}

// Run starts like Start, blocks until ctx is done, then closes the client.
//
//	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
//	defer stop()
//	c.Run(ctx)
func (c *Client) Run(ctx context.Context) error {
	if err := c.Start(); err != nil {
		return err
	}
	<-ctx.Done()
	return c.Close()
}

// DrainTimeout is how long Close lets running command handlers finish.
const DrainTimeout = 10 * time.Second

// Close shuts down: running command handlers get DrainTimeout to finish, then
// subscriptions and connections close. Calls after Close return ErrClosed.
// Do not call Close from a command handler: it would wait for that handler.
// Stop a client from a handler by cancelling the context given to Run.
func (c *Client) Close() error {
	c.mu.Lock()
	if c.closing {
		c.mu.Unlock()
		return nil
	}
	c.closing = true
	c.mu.Unlock()
	// Handlers still running may use the client (publish a result, query), so
	// calls are refused only after the drain.
	c.Commands.drain(DrainTimeout)
	c.mu.Lock()
	c.closed = true
	c.mu.Unlock()
	c.live.close()
	c.http.client.CloseIdleConnections()
	return nil
}
