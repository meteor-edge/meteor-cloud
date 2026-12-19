// Command thermostat shows live data and commands with the Go SDK: it watches
// heating.metrics of every device live and answers set_setpoint commands.
//
//	METEORCLOUD_ENDPOINT=http://localhost:8082 METEORCLOUD_TOKEN_FILE=./token go run .
//
// The application needs subscribe on heating.** and receive_commands. Send it
// a command from another application with
//
//	c.Commands.Call(ctx, "thermostat", "set_setpoint", map[string]float64{"setpoint_c": 21}, meteorcloud.CallOptions{})
package main

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"os/signal"
	"sync"
	"syscall"

	meteorcloud "github.com/meteor-edge/meteor-cloud/sdk/go"
)

func main() {
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	c, err := meteorcloud.FromEnv(meteorcloud.WithLogger(log))
	if err != nil {
		log.Error("settings", "error", err)
		os.Exit(1)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	var mu sync.Mutex
	setpoint := 20.0
	// A command can arrive twice, so the handler sets a value instead of adding to it.
	c.Commands.Handle("set_setpoint", func(ctx context.Context, cmd *meteorcloud.Command) (any, error) {
		var p struct {
			SetpointC *float64 `json:"setpoint_c"`
		}
		if err := cmd.Decode(&p); err != nil || p.SetpointC == nil || *p.SetpointC < 5 || *p.SetpointC > 30 {
			return nil, errors.New("setpoint_c must be a number from 5 to 30")
		}
		mu.Lock()
		setpoint = *p.SetpointC
		mu.Unlock()
		log.Info("setpoint changed", "setpoint_c", *p.SetpointC, "by", cmd.IssuedBy)
		return map[string]float64{"setpoint_c": *p.SetpointC}, nil
	})

	sub, err := c.Telemetry.Subscribe(ctx, "heating.metrics", meteorcloud.SubscribeOptions{})
	if err != nil {
		log.Error("subscribe", "error", err)
		os.Exit(1)
	}
	go func() {
		for ev, err := range sub.All(ctx) {
			if err != nil {
				if ctx.Err() == nil {
					log.Error("subscription ended", "error", err)
				}
				return
			}
			var r struct {
				RoomC float64 `json:"room_temperature_c"`
			}
			_ = ev.Decode(&r)
			mu.Lock()
			want := setpoint
			mu.Unlock()
			if r.RoomC < want-1 {
				log.Warn("room too cold", "device", ev.DeviceID, "room_c", r.RoomC, "setpoint_c", want)
			}
		}
	}()
	if err := c.Run(ctx); err != nil { // handles commands until Ctrl+C, then closes
		log.Error("run", "error", err)
	}
}
