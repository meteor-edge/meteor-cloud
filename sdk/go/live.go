package meteorcloud

import (
	"context"
	"encoding/json"
	"errors"
	"iter"
	"math/rand/v2"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
)

// Close codes of the live connection (contracts/data-plane-v1.md).
const (
	closeSlowConsumer = 4008
	closeUnauthorized = 4401
)

// live is the one WebSocket that carries subscriptions and commands. It
// reconnects on its own and subscribes again after every reconnect. Events
// published while it was down are not replayed; they are in history (Query).
type live struct {
	c *Client

	mu        sync.Mutex
	subs      map[string]*Subscription
	ws        *websocket.Conn
	connected bool
	started   bool
	closed    bool

	ctx    context.Context
	cancel context.CancelFunc
	done   chan struct{}
	ready  chan struct{} // closed and replaced on each connect, for waiters
}

func newLive(c *Client) *live {
	ctx, cancel := context.WithCancel(context.Background())
	return &live{c: c, subs: map[string]*Subscription{}, ctx: ctx, cancel: cancel, done: make(chan struct{}),
		ready: make(chan struct{})}
}

// start launches the connection loop once.
func (l *live) start() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.closed {
		return newError(ErrClosed, "closed", "The client is closed", 0)
	}
	if !l.started {
		l.started = true
		go l.run()
	}
	return nil
}

// Connected reports whether the live connection is up.
func (l *live) isConnected() bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.connected
}

func (l *live) url() string {
	e := l.c.cfg.Endpoint
	if strings.HasPrefix(e, "https://") {
		return "wss://" + strings.TrimPrefix(e, "https://") + "/v1/stream"
	}
	return "ws://" + strings.TrimPrefix(e, "http://") + "/v1/stream"
}

func (l *live) run() {
	defer close(l.done)
	attempt := 0
	for l.ctx.Err() == nil {
		reason, ok := l.connectOnce(&attempt)
		if l.ctx.Err() != nil {
			return
		}
		limit := min(float64(l.c.cfg.ReconnectMaxDelay), 0.5*float64(time.Second)*float64(uint(1)<<min(attempt, 16)))
		delay := time.Duration((0.5 + 0.5*rand.Float64()) * limit)
		attempt++
		if !ok {
			l.c.log.Warn("meteorcloud: live connection down, reconnecting", "reason", reason, "retry_in", delay.Round(time.Millisecond))
		}
		if sleepCtx(l.ctx, delay) != nil {
			return
		}
	}
}

// connectOnce runs one connection until it ends and says why.
func (l *live) connectOnce(attempt *int) (string, bool) {
	token, err := l.c.tokens.get()
	if err != nil {
		return err.Error(), false
	}
	hc := &http.Client{Transport: l.c.http.client.Transport}
	dctx, cancel := context.WithTimeout(l.ctx, l.c.cfg.Timeout)
	ws, resp, err := websocket.Dial(dctx, l.url(), &websocket.DialOptions{
		HTTPClient: hc,
		HTTPHeader: http.Header{"Authorization": {"Bearer " + token}, "User-Agent": {userAgent}},
	})
	cancel()
	if err != nil {
		if resp != nil && resp.StatusCode == http.StatusUnauthorized {
			if !l.c.tokens.refresh() {
				l.refuseWaiting(newError(ErrAuthentication, "unauthorized",
					"MeteorCloud refused the token for the live connection", http.StatusUnauthorized))
			}
			return "token refused", false
		}
		if resp != nil && resp.StatusCode == http.StatusForbidden {
			l.refuseWaiting(newError(ErrPermission, "forbidden",
				"This application may not open a live connection", http.StatusForbidden))
			return "refused with HTTP " + resp.Status, false
		}
		if resp != nil {
			return "refused with HTTP " + resp.Status, false
		}
		return "cannot reach MeteorCloud: " + err.Error(), false
	}
	ws.SetReadLimit(4 << 20)
	l.mu.Lock()
	l.ws = ws
	l.mu.Unlock()
	defer func() {
		l.mu.Lock()
		l.ws, l.connected = nil, false
		l.mu.Unlock()
		_ = ws.CloseNow()
	}()

	// connCtx ends with this connection. A delivery waiting for a full buffer
	// waits on it, so a connection that dies meanwhile is noticed.
	connCtx, endConn := context.WithCancel(l.ctx)
	defer endConn()
	// delivering is set while the read loop waits for room in a full buffer.
	// Then a pong cannot be read, so a missing one says nothing; MeteorCloud
	// ends a reader that stays too slow with 4008.
	var delivering atomic.Bool
	// Our own pings find a connection that died without a close.
	pingCtx, stopPing := context.WithCancel(connCtx)
	defer stopPing()
	go func() {
		t := time.NewTicker(20 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-pingCtx.Done():
				return
			case <-t.C:
				if delivering.Load() {
					continue
				}
				pctx, cancel := context.WithTimeout(pingCtx, 20*time.Second)
				err := ws.Ping(pctx)
				cancel()
				if err != nil && pingCtx.Err() == nil && !delivering.Load() {
					endConn()
					_ = ws.CloseNow()
					return
				}
			}
		}
	}()

	for {
		_, raw, err := ws.Read(l.ctx)
		if err != nil {
			switch websocket.CloseStatus(err) {
			case closeUnauthorized:
				l.c.tokens.refresh()
				return "credential revoked or expired", false
			case closeSlowConsumer:
				return "this application reads events too slowly; some live events were skipped", false
			case -1:
				return "connection lost: " + err.Error(), false
			}
			return "closed by MeteorCloud: " + err.Error(), false
		}
		var frame struct {
			Type         string          `json:"type"`
			ID           string          `json:"id"`
			Subscription string          `json:"subscription"`
			Event        json.RawMessage `json:"event"`
			Command      json.RawMessage `json:"command"`
			Code         string          `json:"code"`
			Message      string          `json:"message"`
		}
		if json.Unmarshal(raw, &frame) != nil {
			continue
		}
		switch frame.Type {
		case "ready":
			*attempt = 0
			l.onReady(ws)
		case "subscribed":
			if sub := l.sub(frame.ID); sub != nil {
				sub.confirm(nil)
			}
		case "event":
			sub := l.sub(frame.Subscription)
			if sub == nil {
				continue
			}
			var ev Event
			if json.Unmarshal(frame.Event, &ev) != nil {
				continue
			}
			delivering.Store(true)
			ok := sub.deliver(connCtx, ev)
			delivering.Store(false)
			if !ok && connCtx.Err() != nil {
				return "connection lost while a subscription buffer was full", false
			}
		case "command":
			var cmd Command
			if json.Unmarshal(frame.Command, &cmd) == nil {
				l.c.Commands.onCommand(cmd)
			}
		case "error":
			e := newError(ErrValidation, frame.Code, frame.Message, 0)
			if frame.Code == "forbidden_stream" {
				e.Kind = ErrPermission
			}
			sub := l.sub(frame.ID)
			if sub == nil {
				l.c.log.Error("meteorcloud: live connection error", "code", frame.Code, "message", frame.Message)
				continue
			}
			if !sub.confirm(e) {
				// Refused after a reconnect, e.g. the permission was removed meanwhile.
				l.remove(sub.ID)
				sub.fail(e)
			}
		}
	}
}

func (l *live) onReady(ws *websocket.Conn) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.connected = true
	close(l.ready)
	l.ready = make(chan struct{})
	for _, sub := range l.subs {
		l.sendLocked(ws, sub.frame)
	}
}

// sendLocked writes a frame; a failed write ends the connection, and the loop
// reconnects and subscribes again. l.mu must be held.
func (l *live) sendLocked(ws *websocket.Conn, frame any) {
	if ws == nil {
		return
	}
	raw, _ := json.Marshal(frame)
	ctx, cancel := context.WithTimeout(l.ctx, l.c.cfg.Timeout)
	defer cancel()
	if err := ws.Write(ctx, websocket.MessageText, raw); err != nil {
		_ = ws.CloseNow()
	}
}

// refuseWaiting hands err to every Subscribe call still waiting for its
// confirmation, after the connection itself was refused. Confirmed
// subscriptions keep reconnecting, so a token fixed later still works.
func (l *live) refuseWaiting(err *Error) {
	l.c.log.Error("meteorcloud: live connection refused", "code", err.Code, "status", err.Status)
	l.mu.Lock()
	subs := make([]*Subscription, 0, len(l.subs))
	for _, s := range l.subs {
		subs = append(subs, s)
	}
	l.mu.Unlock()
	for _, s := range subs {
		s.confirmWaiting(err)
	}
}

func (l *live) sub(id string) *Subscription {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.subs[id]
}

func (l *live) add(sub *Subscription) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.closed {
		return newError(ErrClosed, "closed", "The client is closed", 0)
	}
	if len(l.subs) >= 64 {
		return newError(ErrValidation, "too_many_subscriptions", "At most 64 subscriptions per client", 0)
	}
	l.subs[sub.ID] = sub
	if l.connected {
		l.sendLocked(l.ws, sub.frame)
	}
	return nil
}

func (l *live) remove(id string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if _, ok := l.subs[id]; !ok {
		return
	}
	delete(l.subs, id)
	if l.connected {
		l.sendLocked(l.ws, map[string]any{"op": "unsubscribe", "id": id})
	}
}

// close ends every subscription and the connection.
func (l *live) close() {
	l.mu.Lock()
	if l.closed {
		l.mu.Unlock()
		return
	}
	l.closed = true
	started := l.started
	subs := make([]*Subscription, 0, len(l.subs))
	for _, s := range l.subs {
		subs = append(subs, s)
	}
	l.subs = map[string]*Subscription{}
	if l.ws != nil {
		_ = l.ws.Close(websocket.StatusNormalClosure, "client closing")
	}
	l.mu.Unlock()
	for _, s := range subs {
		s.fail(nil)
	}
	l.cancel()
	if started {
		<-l.done
	}
}

// SubscribeOptions narrow a subscription to one publisher.
type SubscribeOptions struct {
	DeviceID    string
	Application string
}

// Subscription receives events of one stream pattern as they are stored.
// Read it with Next or All. A full buffer makes the SDK stop reading the
// connection, so no event is dropped by the SDK; while it is full, the other
// subscriptions and commands on the client wait too. A reader that stays too
// slow is disconnected by MeteorCloud (close 4008) and the SDK reconnects.
type Subscription struct {
	ID     string
	Stream string

	l         *live
	frame     map[string]any
	events    chan Event
	done      chan struct{}
	once      sync.Once
	errMu     sync.Mutex
	err       error
	confMu    sync.Mutex
	confirmCh chan error // nil once confirmed or no longer awaited
}

// Subscribe receives messages as they are stored. stream may be a pattern:
// "*" matches one name segment and a trailing "**" one or more ("energy.*",
// "alerts.**"). It waits until MeteorCloud confirms the subscription; a refusal
// returns ErrPermission or ErrValidation. If MeteorCloud cannot be reached in
// time the subscription is returned anyway and becomes active once it is.
func (s *Streams) Subscribe(ctx context.Context, stream string, opts SubscribeOptions) (*Subscription, error) {
	if err := s.c.checkOpen(); err != nil {
		return nil, err
	}
	l := s.c.live
	sub := &Subscription{ID: "s-" + newKey()[:12], Stream: stream, l: l,
		events: make(chan Event, s.c.cfg.SubscriptionBuffer), done: make(chan struct{}), confirmCh: make(chan error, 1)}
	sub.frame = map[string]any{"op": "subscribe", "id": sub.ID, "stream": stream, "kind": s.kind,
		"device_id": opts.DeviceID, "application": opts.Application}
	if err := l.start(); err != nil {
		return nil, err
	}
	sub.confMu.Lock()
	wait := sub.confirmCh
	sub.confMu.Unlock()
	if err := l.add(sub); err != nil {
		return nil, err
	}
	timer := time.NewTimer(s.c.cfg.Timeout)
	defer timer.Stop()
	select {
	case err := <-wait:
		if err != nil {
			l.remove(sub.ID)
			sub.fail(err)
			return nil, err
		}
	case <-timer.C:
		sub.confMu.Lock()
		sub.confirmCh = nil // a refusal from now on ends the subscription instead
		var pending error
		answered := false
		select {
		case pending = <-wait: // answered just as the timer fired
			answered = true
		default:
		}
		sub.confMu.Unlock()
		if answered {
			if pending != nil {
				l.remove(sub.ID)
				sub.fail(pending)
				return nil, pending
			}
			return sub, nil
		}
		s.c.log.Warn("meteorcloud: subscription not confirmed yet; it becomes active when MeteorCloud is reachable", "stream", stream)
	case <-ctx.Done():
		l.remove(sub.ID)
		sub.fail(nil)
		return nil, ctx.Err()
	}
	return sub, nil
}

// confirm delivers the service's answer to a waiting Subscribe. It reports
// false when nobody waits any more (the subscription was confirmed before).
func (s *Subscription) confirm(err error) bool {
	s.confMu.Lock()
	defer s.confMu.Unlock()
	if s.confirmCh == nil {
		return err == nil
	}
	s.confirmCh <- err
	s.confirmCh = nil
	return true
}

// confirmWaiting answers a Subscribe that still waits; confirmed
// subscriptions are left alone.
func (s *Subscription) confirmWaiting(err error) {
	s.confMu.Lock()
	defer s.confMu.Unlock()
	if s.confirmCh != nil {
		s.confirmCh <- err
		s.confirmCh = nil
	}
}

// deliver blocks while the buffer is full. It reports false when the event was
// not buffered because the subscription or ctx ended.
func (s *Subscription) deliver(ctx context.Context, ev Event) bool {
	select {
	case s.events <- ev:
		return true
	case <-s.done:
	case <-ctx.Done():
	}
	return false
}

func (s *Subscription) fail(err error) {
	s.once.Do(func() {
		s.errMu.Lock()
		s.err = err
		s.errMu.Unlock()
		close(s.done)
	})
}

// Err is why the subscription ended: nil while it runs or after Close, an
// ErrPermission or ErrValidation when MeteorCloud refused it after a reconnect.
func (s *Subscription) Err() error {
	s.errMu.Lock()
	defer s.errMu.Unlock()
	return s.err
}

// Done is closed when the subscription ends.
func (s *Subscription) Done() <-chan struct{} { return s.done }

// Next returns the next event. Events already buffered are returned even after
// the subscription ended; then it returns Err(), or ErrClosed.
func (s *Subscription) Next(ctx context.Context) (Event, error) {
	select {
	case ev := <-s.events:
		return ev, nil
	default:
	}
	select {
	case ev := <-s.events:
		return ev, nil
	case <-s.done:
		select {
		case ev := <-s.events:
			return ev, nil
		default:
		}
		if err := s.Err(); err != nil {
			return Event{}, err
		}
		return Event{}, newError(ErrClosed, "closed", "The subscription is closed", 0)
	case <-ctx.Done():
		return Event{}, ctx.Err()
	}
}

// All iterates events until the subscription ends or ctx is done. The loop
// ends without an error after Close.
func (s *Subscription) All(ctx context.Context) iter.Seq2[Event, error] {
	return func(yield func(Event, error) bool) {
		for {
			ev, err := s.Next(ctx)
			if errors.Is(err, ErrClosed) {
				return
			}
			if !yield(ev, err) || err != nil {
				return
			}
		}
	}
}

// Close ends the subscription.
func (s *Subscription) Close() error {
	s.l.remove(s.ID)
	s.fail(nil)
	return nil
}
