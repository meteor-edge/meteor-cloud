package meteorcloud

import (
	"container/list"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

// HandlerFunc handles one command. Its result, anything that encodes to JSON,
// becomes the command result (a value that is not a JSON object is sent as
// {"value": ...}); an error marks the command failed with its text. ctx ends
// when the client closes and the handler outlasted the drain time.
//
// A command can be delivered more than once (after a reconnect, for example),
// so a handler should be safe to repeat.
type HandlerFunc func(ctx context.Context, cmd *Command) (any, error)

// Commands sends commands to applications and handles commands sent to this one.
type Commands struct {
	c *Client

	mu       sync.Mutex
	handlers map[string]HandlerFunc
	running  map[string]bool
	finished map[string]*list.Element // command id -> outcome, most recent last
	order    *list.List
	closing  bool
	wg       sync.WaitGroup
	slots    chan struct{}
	ctx      context.Context
	cancel   context.CancelFunc
}

type outcome struct {
	id, status string
	result     json.RawMessage
	errText    string
}

const (
	maxRunning  = 8
	maxFinished = 1000
)

func newCommands(c *Client) *Commands {
	ctx, cancel := context.WithCancel(context.Background())
	return &Commands{c: c, handlers: map[string]HandlerFunc{}, running: map[string]bool{},
		finished: map[string]*list.Element{}, order: list.New(), slots: make(chan struct{}, maxRunning), ctx: ctx, cancel: cancel}
}

// SendOptions for Send.
type SendOptions struct {
	// DeviceID targets the copy of the application on one device.
	DeviceID string
	// Timeout is how long the target may take once it has the command (default 60 s).
	Timeout time.Duration
	// ExpiresIn is how long MeteorCloud keeps trying to deliver it (default 1 h).
	ExpiresIn time.Duration
	// MaxAttempts limits deliveries; 0 redelivers until the command expires.
	MaxAttempts int
	// IdempotencyKey makes Send safe to repeat; the same key returns the existing
	// command. Empty: the SDK generates one, which it reuses for its own retries.
	IdempotencyKey string
}

func wholeSeconds(d time.Duration) int { return max(1, int(d/time.Second)) }

// Send sends a command to an application of the same organization and returns
// at once. Follow it with Wait, or use Call.
func (cm *Commands) Send(ctx context.Context, application, name string, payload any, opts SendOptions) (*Command, error) {
	if err := cm.c.checkOpen(); err != nil {
		return nil, err
	}
	if payload == nil {
		payload = map[string]any{}
	}
	data, err := encodeData(payload)
	if err != nil {
		return nil, err
	}
	body := map[string]any{"application": application, "name": name, "payload": data}
	key := opts.IdempotencyKey
	if key == "" {
		key = newKey()
	}
	body["idempotency_key"] = key
	if opts.DeviceID != "" {
		body["device_id"] = opts.DeviceID
	}
	if opts.Timeout > 0 {
		body["timeout_seconds"] = wholeSeconds(opts.Timeout)
	}
	if opts.ExpiresIn > 0 {
		body["expires_in_seconds"] = wholeSeconds(opts.ExpiresIn)
	}
	if opts.MaxAttempts > 0 {
		body["max_attempts"] = opts.MaxAttempts
	}
	var cmd Command
	if err := cm.c.http.request(ctx, http.MethodPost, "/v1/commands", nil, body, &cmd); err != nil {
		return nil, err
	}
	return &cmd, nil
}

// Get returns a command, for its issuer or its target.
func (cm *Commands) Get(ctx context.Context, id string) (*Command, error) {
	if err := cm.c.checkOpen(); err != nil {
		return nil, err
	}
	var cmd Command
	if err := cm.c.http.request(ctx, http.MethodGet, "/v1/commands/"+url.PathEscape(id), nil, nil, &cmd); err != nil {
		return nil, err
	}
	return &cmd, nil
}

// Wait waits until the command is SUCCEEDED, FAILED or TIMEOUT and returns it.
// With timeout > 0 it returns an ErrCommandTimeout error after that long, with
// the command as last seen in Error.Command.
func (cm *Commands) Wait(ctx context.Context, id string, timeout time.Duration) (*Command, error) {
	wctx := ctx
	if timeout > 0 {
		var cancel context.CancelFunc
		wctx, cancel = context.WithTimeout(ctx, timeout)
		defer cancel()
	}
	pause := 200 * time.Millisecond
	var last *Command
	timedOut := func() error {
		state := "unknown"
		if last != nil {
			state = last.State
		}
		return &Error{Kind: ErrCommandTimeout, Code: "wait_timeout", Command: last,
			Message: fmt.Sprintf("Command %s is still %s after %s", id, state, timeout)}
	}
	for {
		cmd, err := cm.Get(wctx, id)
		if err != nil {
			if ctx.Err() == nil && wctx.Err() != nil {
				return nil, timedOut()
			}
			return nil, err
		}
		last = cmd
		if cmd.Done() {
			return cmd, nil
		}
		if sleepCtx(wctx, pause) != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			return nil, timedOut()
		}
		pause = min(pause*3/2, 2*time.Second)
	}
}

// CallOptions for Call.
type CallOptions struct {
	DeviceID string
	// Timeout for the whole call (default 60 s).
	Timeout time.Duration
}

// Call sends a command, waits for it and returns its result. A command that
// does not succeed returns an ErrCommand error whose Code is the final state
// in lower case ("failed", "timeout") and whose Command holds the details.
func (cm *Commands) Call(ctx context.Context, application, name string, payload any, opts CallOptions) (json.RawMessage, error) {
	timeout := opts.Timeout
	if timeout <= 0 {
		timeout = 60 * time.Second
	}
	cmd, err := cm.Send(ctx, application, name, payload, SendOptions{DeviceID: opts.DeviceID, Timeout: timeout, ExpiresIn: timeout})
	if err != nil {
		return nil, err
	}
	if cmd, err = cm.Wait(ctx, cmd.ID, timeout+15*time.Second); err != nil {
		return nil, err
	}
	if !cmd.Succeeded() {
		msg := cmd.Error
		if msg == "" {
			msg = "Command ended as " + cmd.State
		}
		return nil, &Error{Kind: ErrCommand, Code: strings.ToLower(cmd.State), Message: msg, Command: cmd}
	}
	if len(cmd.Result) == 0 || string(cmd.Result) == "null" {
		return json.RawMessage("{}"), nil
	}
	return cmd.Result, nil
}

// Handle registers the handler for commands called name. "*" handles every
// command without a handler of its own. Commands are taken once the live
// connection is up (Client.Start, Client.Run, or a Subscribe); register
// handlers before that. Until a handler exists, commands are left to
// MeteorCloud, which delivers them again.
func (cm *Commands) Handle(name string, fn HandlerFunc) {
	cm.mu.Lock()
	cm.handlers[name] = fn
	cm.mu.Unlock()
}

// onCommand is called by the live connection for each delivered command. It
// must not block the connection.
func (cm *Commands) onCommand(cmd Command) {
	cm.mu.Lock()
	if len(cm.handlers) == 0 {
		// Nothing registered (yet): leave it unacknowledged, MeteorCloud
		// delivers it again.
		cm.mu.Unlock()
		return
	}
	if cm.closing || cm.running[cmd.ID] {
		// Closing: a new command is left unacknowledged and MeteorCloud delivers
		// it again to the next connection.
		cm.mu.Unlock()
		return
	}
	cm.running[cmd.ID] = true
	var done *outcome
	if el, ok := cm.finished[cmd.ID]; ok {
		done = el.Value.(*outcome)
	}
	cm.wg.Add(1)
	cm.mu.Unlock()
	go func() {
		defer func() {
			cm.mu.Lock()
			delete(cm.running, cmd.ID)
			cm.mu.Unlock()
			cm.wg.Done()
		}()
		if done != nil {
			// Delivered again because the final acknowledgement was lost: repeat
			// the acknowledgement, do not run the handler twice.
			cm.ack(cmd.ID, done.status, done.result, done.errText)
			return
		}
		cm.execute(&cmd)
	}()
}

func (cm *Commands) execute(cmd *Command) {
	cm.mu.Lock()
	handler := cm.handlers[cmd.Name]
	if handler == nil {
		handler = cm.handlers["*"]
	}
	cm.mu.Unlock()
	var o outcome
	if handler == nil {
		if !cm.received(cmd) {
			return
		}
		o = outcome{id: cmd.ID, status: "failed", errText: fmt.Sprintf("This application has no handler for command %q", cmd.Name)}
	} else {
		// A slot first, then "received": the command's time limit starts at
		// "received", so it must not run out while the command waits for a slot.
		select {
		case cm.slots <- struct{}{}:
		case <-cm.ctx.Done():
			return
		}
		defer func() { <-cm.slots }()
		cm.mu.Lock()
		closing := cm.closing
		cm.mu.Unlock()
		if closing {
			// Leave a command that waited for a slot unacknowledged, so
			// MeteorCloud delivers it to the next connection.
			return
		}
		if !cm.received(cmd) {
			return
		}
		cm.ack(cmd.ID, "executing", nil, "")
		o = cm.call(handler, cmd)
	}
	cm.remember(o)
	cm.ack(cmd.ID, o.status, o.result, o.errText)
}

func (cm *Commands) call(handler HandlerFunc, cmd *Command) (o outcome) {
	o.id = cmd.ID
	defer func() {
		if p := recover(); p != nil {
			cm.c.log.Error("meteorcloud: command handler panicked", "command", cmd.Name, "command_id", cmd.ID, "panic", p)
			o.status, o.result, o.errText = "failed", nil, fmt.Sprintf("panic: %v", p)
		}
	}()
	result, err := handler(cm.ctx, cmd)
	if err != nil {
		cm.c.log.Warn("meteorcloud: command handler failed", "command", cmd.Name, "command_id", cmd.ID, "error", err)
		o.status, o.errText = "failed", err.Error()
		return o
	}
	raw, err := json.Marshal(result)
	if err == nil && result != nil {
		if trimmed := strings.TrimSpace(string(raw)); !strings.HasPrefix(trimmed, "{") {
			raw, err = json.Marshal(map[string]any{"value": json.RawMessage(raw)})
		}
	}
	if err != nil {
		o.status, o.errText = "failed", "the handler's result is not JSON: "+err.Error()
		return o
	}
	o.status = "succeeded"
	if result != nil {
		o.result = raw
	}
	return o
}

func (cm *Commands) remember(o outcome) {
	cm.mu.Lock()
	defer cm.mu.Unlock()
	cm.finished[o.id] = cm.order.PushBack(&o)
	for cm.order.Len() > maxFinished {
		oldest := cm.order.Front()
		cm.order.Remove(oldest)
		delete(cm.finished, oldest.Value.(*outcome).id)
	}
}

// received tells MeteorCloud the command arrived; false means do not run it.
// Only a clear refusal stops the command. When the answer is lost the service
// may have recorded the receipt and will not send the command again, so it runs.
// When the answer shows the command already moved past RECEIVED (an instance
// is executing or finished it, or it timed out), it does not run.
func (cm *Commands) received(cmd *Command) bool {
	var answer Command
	err := cm.ackErr(cmd.ID, "received", nil, "", &answer)
	if err == nil {
		if answer.State != "" && answer.State != StateReceived {
			cm.c.log.Warn("meteorcloud: command already "+answer.State+" on MeteorCloud; not running it", "command_id", cmd.ID)
			return false
		}
		return true
	}
	for _, refusal := range []error{ErrAuthentication, ErrPermission, ErrNotFound, ErrValidation} {
		if errors.Is(err, refusal) {
			cm.c.log.Warn("meteorcloud: command refused by MeteorCloud; not running it", "command_id", cmd.ID, "error", err)
			return false
		}
	}
	cm.c.log.Warn("meteorcloud: command receipt not confirmed; running it anyway", "command_id", cmd.ID, "error", err)
	return true
}

func (cm *Commands) ack(id, status string, result json.RawMessage, errText string) {
	if err := cm.ackErr(id, status, result, errText, nil); err != nil {
		cm.c.log.Warn("meteorcloud: command acknowledgement failed", "command_id", id, "status", status, "error", err)
	}
}

func (cm *Commands) ackErr(id, status string, result json.RawMessage, errText string, answer *Command) error {
	var out any // stays an untyped nil without an answer
	if answer != nil {
		out = answer
	}
	body := map[string]any{"status": status}
	if result != nil {
		body["result"] = result
	}
	if errText != "" {
		if len(errText) > 2000 {
			errText = errText[:2000]
		}
		body["error"] = errText
	}
	// Not cancelled by the drain: a handler that finishes while the client
	// closes still reports its result; the retry time bounds the call.
	return cm.c.http.request(context.WithoutCancel(cm.ctx), http.MethodPost, "/v1/commands/"+url.PathEscape(id)+"/ack", nil, body, out)
}

// drain stops taking commands, waits up to timeout for running handlers, then
// cancels the context of the ones still running and gives them 5 s more to
// report. A command whose handler never reports ends in TIMEOUT on the service
// (it is not delivered again once received).
func (cm *Commands) drain(timeout time.Duration) {
	cm.mu.Lock()
	cm.closing = true
	cm.mu.Unlock()
	finished := make(chan struct{})
	go func() { cm.wg.Wait(); close(finished) }()
	select {
	case <-finished:
	case <-time.After(timeout):
		cm.cancel()
		select {
		case <-finished:
		case <-time.After(5 * time.Second):
		}
	}
	cm.cancel()
}
