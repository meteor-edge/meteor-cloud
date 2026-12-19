package main

import (
	"context"
	"encoding/json"
	"errors"
	"sync"
	"time"

	meteorcloud "github.com/meteor-edge/meteor-cloud/sdk/go"
)

func init() {
	capabilities = []string{"commands", "live", "ws_commands"}
	extraOps["subscribe"] = opSubscribe
	extraOps["send_command"] = opSendCommand
	extraOps["get_command"] = opGetCommand
	extraOps["wait_command"] = opWaitCommand
	extraOps["call_command"] = opCallCommand
	extraOps["handle_commands"] = opHandleCommands
}

func ms(v float64) time.Duration { return time.Duration(v * float64(time.Millisecond)) }

func nested(s step) []step {
	list, _ := s["during"].([]any)
	out := make([]step, 0, len(list))
	for _, v := range list {
		out = append(out, step(v.(map[string]any)))
	}
	return out
}

func opSubscribe(r *runner, s step, outcome map[string]any) (any, error) {
	outcome["during"] = []any{}
	sub, err := r.streams(s).Subscribe(r.ctx, s.str("stream"),
		meteorcloud.SubscribeOptions{DeviceID: s.str("device_id"), Application: s.str("application")})
	if err != nil {
		return nil, err
	}
	defer sub.Close()
	outcome["during"] = r.run(nested(s))
	ctx, cancel := context.WithTimeout(r.ctx, ms(s.num("timeout_ms", 5000)))
	defer cancel()
	list := []any{}
	for len(list) < int(s.num("count", 1)) {
		ev, err := sub.Next(ctx)
		if errors.Is(err, context.DeadlineExceeded) {
			break
		}
		if err != nil {
			return nil, err
		}
		list = append(list, eventMap(ev))
		time.Sleep(ms(s.num("read_delay_ms", 0)))
	}
	time.Sleep(ms(s.num("hold_ms", 0)))
	return map[string]any{"events": list}, nil
}

func commandMap(c *meteorcloud.Command) map[string]any {
	var payload, result any
	_ = json.Unmarshal(c.Payload, &payload)
	if len(c.Result) > 0 {
		_ = json.Unmarshal(c.Result, &result)
	}
	return map[string]any{"id": c.ID, "name": c.Name, "payload": payload, "state": c.State, "application": c.Application,
		"device_id": nilIfEmpty(c.DeviceID), "result": result, "error": nilIfEmpty(c.Error), "attempts": c.Attempts}
}

func payloadOf(s step) any {
	if p, ok := s["payload"]; ok {
		return p
	}
	return nil
}

func opSendCommand(r *runner, s step, _ map[string]any) (any, error) {
	cmd, err := r.client(s.str("client")).Commands.Send(r.ctx, s.str("application"), s.str("name"), payloadOf(s),
		meteorcloud.SendOptions{DeviceID: s.str("device_id"), Timeout: seconds(s.num("timeout_s", 0)),
			ExpiresIn: seconds(s.num("expires_in_s", 0)), MaxAttempts: int(s.num("max_attempts", 0)),
			IdempotencyKey: s.str("idempotency_key")})
	if err != nil {
		return nil, err
	}
	r.lastCommand = cmd.ID
	return commandMap(cmd), nil
}

func (r *runner) commandID(s step) string {
	if id := s.str("id"); id != "" && id != "$last" {
		return id
	}
	return r.lastCommand
}

func opGetCommand(r *runner, s step, _ map[string]any) (any, error) {
	cmd, err := r.client(s.str("client")).Commands.Get(r.ctx, r.commandID(s))
	if err != nil {
		return nil, err
	}
	return commandMap(cmd), nil
}

func opWaitCommand(r *runner, s step, _ map[string]any) (any, error) {
	cmd, err := r.client(s.str("client")).Commands.Wait(r.ctx, r.commandID(s), ms(s.num("timeout_ms", 0)))
	if err != nil {
		return nil, err
	}
	return commandMap(cmd), nil
}

func opCallCommand(r *runner, s step, _ map[string]any) (any, error) {
	raw, err := r.client(s.str("client")).Commands.Call(r.ctx, s.str("application"), s.str("name"), payloadOf(s),
		meteorcloud.CallOptions{DeviceID: s.str("device_id"), Timeout: seconds(s.num("timeout_s", 60))})
	if err != nil {
		return nil, err
	}
	var result any
	_ = json.Unmarshal(raw, &result)
	return map[string]any{"result": result}, nil
}

func opHandleCommands(r *runner, s step, outcome map[string]any) (any, error) {
	outcome["during"] = []any{}
	name := s.str("client")
	c := r.client(name)
	var mu sync.Mutex
	calls := []any{}
	handlers, _ := s["handlers"].(map[string]any)
	for cmdName, rawSpec := range handlers {
		spec := step(rawSpec.(map[string]any))
		c.Commands.Handle(cmdName, func(ctx context.Context, cmd *meteorcloud.Command) (any, error) {
			var payload any
			_ = json.Unmarshal(cmd.Payload, &payload)
			mu.Lock()
			calls = append(calls, map[string]any{"name": cmd.Name, "id": cmd.ID, "payload": payload})
			mu.Unlock()
			time.Sleep(ms(spec.num("sleep_ms", 0)))
			if spec.has("fail") {
				return nil, errors.New(spec.str("fail"))
			}
			if spec["echo"] == true {
				return payload, nil
			}
			return spec["result"], nil
		})
	}
	if err := c.Start(); err != nil {
		return nil, err
	}
	defer func() {
		c.Close()
		delete(r.clients, name)
	}()
	outcome["during"] = r.run(nested(s))
	deadline := time.Now().Add(ms(s.num("timeout_ms", 5000)))
	for time.Now().Before(deadline) {
		mu.Lock()
		n := len(calls)
		mu.Unlock()
		if n >= int(s.num("count", 1)) {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	time.Sleep(ms(s.num("hold_ms", 0)))
	c.Close()
	mu.Lock()
	defer mu.Unlock()
	return map[string]any{"calls": append([]any{}, calls...)}, nil
}
