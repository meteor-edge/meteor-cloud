# MeteorCloud SDK for Go

Publish, query, aggregate and subscribe to application data and exchange commands from Go programs on edge devices and in the cloud. It speaks the same protocol ([data plane v1](../../contracts/data-plane-v1.md)) and passes the same [conformance cases](../conformance/README.md) as the Python SDK.

- Module `github.com/meteor-edge/meteor-cloud/sdk/go`, package `meteorcloud`, Go 1.23 or newer.
- One dependency: [`github.com/coder/websocket`](https://github.com/coder/websocket) (ISC) for the live connection.

```bash
go get github.com/meteor-edge/meteor-cloud/sdk/go@latest
```

Releases are tags `sdk/go/v<version>` ([how SDKs are released](../../docs/data-plane/sdks.md#releasing-an-sdk)).

## Quick start

```go
ctx := context.Background()
c, err := meteorcloud.FromEnv()  // METEORCLOUD_ENDPOINT, METEORCLOUD_TOKEN_FILE, ...
if err != nil {
	log.Fatal(err)
}
defer c.Close()

_, err = c.Telemetry.Publish(ctx, "heating.metrics", map[string]any{"temperature_c": 21.5})
```

On a device MeteorCloud sets the variables and mounts the token. Elsewhere set them yourself:

| Variable | Default | Meaning |
| --- | --- | --- |
| `METEORCLOUD_ENDPOINT` | required | Data API base URL. `http://` only to localhost, a private address or a single-label host, unless `METEORCLOUD_ALLOW_INSECURE=true` |
| `METEORCLOUD_TOKEN_FILE` | `/run/secrets/meteorcloud-token` | Token file. Read again when it changes, so rotation needs no restart |
| `METEORCLOUD_TOKEN` | | The token itself, instead of the file |
| `METEORCLOUD_CA_FILE` | | CA bundle for a private certificate authority |
| `METEORCLOUD_TIMEOUT` | `10` | Seconds for one HTTP request |
| `METEORCLOUD_RETRY_TIME` | `30` | Seconds a call keeps retrying network errors, 429 and 503 |

Or build a `meteorcloud.Config` and call `meteorcloud.New(cfg)`.

## Publish

```go
// data is anything that encodes to a JSON object: a map or a struct.
res, err := c.Telemetry.Publish(ctx, "heating.metrics", reading)

// Own id (safe to repeat after a crash), time, sequence number or type:
c.Events.PublishMessage(ctx, "heating.events", meteorcloud.Message{
	Data: map[string]string{"type": "compressor_start"}, Type: "compressor_start", Time: at, ID: "dev-1:" + at.UTC().Format("20060102T150405Z")})

// Many at once, 500 per request; one result per message, check r.OK():
results, err := c.Telemetry.PublishMany(ctx, "heating.metrics", messages)
```

`Telemetry`, `Events` and `Inference` are the three kinds of data; they behave the same. Publish returns once the message is durably stored (`stored`) or queued (`accepted`); both are success. Without an `ID` the SDK generates a UUIDv7 before the first try and reuses it for its retries, so a retry is reported `duplicate`, never stored twice.

## Query and aggregate

```go
page, err := c.Telemetry.Query(ctx, "heating.metrics", meteorcloud.QueryOptions{
	Start: time.Now().Add(-time.Hour), Limit: 100, DeviceID: "dev-1", Where: map[string]any{"heating": true}})
next, err := c.Telemetry.Query(ctx, "heating.metrics", meteorcloud.QueryOptions{Cursor: page.NextCursor})

for ev, err := range c.Telemetry.QueryAll(ctx, "heating.metrics", meteorcloud.QueryOptions{}) {
	if err != nil {
		return err
	}
	var r Reading
	_ = ev.Decode(&r)
}

buckets, err := c.Telemetry.Aggregate(ctx, "heating.metrics", meteorcloud.AggregateOptions{
	Field: "room_temperature_c", Function: "avg", Bucket: "5m", Start: time.Now().Add(-6 * time.Hour)})
```

## Live data

```go
sub, err := c.Telemetry.Subscribe(ctx, "heating.*", meteorcloud.SubscribeOptions{DeviceID: "dev-1"})
if err != nil {
	return err // ErrPermission when the application may not subscribe there
}
defer sub.Close()
for ev, err := range sub.All(ctx) {
	if err != nil {
		return err
	}
	fmt.Println(ev.DeviceID, ev.Stream, string(ev.Data))
}
```

`*` matches one name segment, a trailing `**` one or more. All subscriptions share one WebSocket, which reconnects with backoff and subscribes again by itself; after close 4401 it reads the token file again first. Events published while it was down are not replayed: read them with `Query`. Each subscription buffers `Config.SubscriptionBuffer` events (1000); when the buffer is full the SDK stops reading instead of dropping. While it is full the other subscriptions and commands of the client wait too, so read every subscription promptly. A reader that stays too slow is disconnected by MeteorCloud (4008), and the SDK reconnects.

## Commands

```go
// Send and wait for the result:
result, err := c.Commands.Call(ctx, "thermostat", "set_setpoint", map[string]float64{"setpoint_c": 21},
	meteorcloud.CallOptions{Timeout: 30 * time.Second})

// Or in two steps:
cmd, err := c.Commands.Send(ctx, "thermostat", "set_setpoint", payload, meteorcloud.SendOptions{DeviceID: "dev-1"})
cmd, err = c.Commands.Wait(ctx, cmd.ID, time.Minute)

// Handle commands sent to this application (it needs receive_commands):
c.Commands.Handle("set_setpoint", func(ctx context.Context, cmd *meteorcloud.Command) (any, error) {
	var p struct{ SetpointC float64 `json:"setpoint_c"` }
	if err := cmd.Decode(&p); err != nil {
		return nil, err // the command ends FAILED with this text
	}
	return map[string]float64{"setpoint_c": p.SetpointC}, nil // the command result
})
c.Run(ctx) // handles commands until ctx ends, then closes the client
```

The SDK acknowledges `received` before a handler runs and `succeeded` or `failed` after it. A command can be delivered more than once, so handlers must be safe to repeat; a command that already finished in this process is acknowledged again without running twice. When the answer to `received` shows the command already moved on (an instance is executing or finished it, or it timed out), the handler does not run. Without a `DeviceID`, every connected instance of the application gets the command, and instances that receive it at the same moment may each run it: target one device, or make the handler safe to run twice. Register handlers before the live connection opens (`Start`, `Run` or the first `Subscribe`). At most 8 handlers run at once. `Close` gives running handlers 10 s to finish. `Call` returns an `ErrCommand` error (Code `failed` or `timeout`) when the command does not succeed, and `Wait` an `ErrCommandTimeout` error when it runs out of time.

## Errors

Every error is a `*meteorcloud.Error` with the service's `Code`. Test its kind with `errors.Is`:

| Kind | When |
| --- | --- |
| `ErrConfiguration` | Endpoint or token missing, malformed or unreadable |
| `ErrAuthentication` | Token invalid, expired or revoked (401) |
| `ErrPermission` | Not allowed on this stream or command (403) |
| `ErrValidation` | Refused as invalid; repeating it will not help (400, 413) |
| `ErrNotFound` | 404 |
| `ErrRateLimited` | 429 until `RetryTime` ran out |
| `ErrUnavailable` | Unreachable, 5xx or 503 until `RetryTime` ran out. Publishing again is safe |
| `ErrPublish` | One message rejected; `Code` says why |
| `ErrCommand`, `ErrCommandTimeout` | A command did not succeed, or waiting for it ran out of time |
| `ErrClosed` | The client or subscription was closed |

Network errors, 429, 502, 503 and 504 are retried with exponential backoff and full jitter, honouring `Retry-After` (at most 30 s), until `RetryTime` runs out. A context that ends stops the retries.

## Examples

- [`examples/heating-sim`](examples/heating-sim): the Go version of the Python heating simulator, five heat pumps publishing `heating.metrics` and `heating.events` so the console's App data charts can be checked.
- [`examples/thermostat`](examples/thermostat): subscribes to `heating.metrics` live and answers `set_setpoint` commands.

## Tests

```bash
make sdk-go-test                 # gofmt, vet, go test -race; integration tests start the real data plane
make sdk-conformance SDKS=go     # the shared conformance cases
```
