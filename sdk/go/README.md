# MeteorCloud SDK for Go

Publish, query and aggregate application data from Go programs on edge devices and in the cloud. It speaks the same protocol ([data plane v1](../../contracts/data-plane-v1.md)) and passes the same [conformance cases](../conformance/README.md) as the Python SDK.

- Module `github.com/meteor-edge/meteor-cloud/sdk/go`, package `meteorcloud`, Go 1.23 or newer.
- Standard library only.

```bash
go get github.com/meteor-edge/meteor-cloud/sdk/go
```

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
| `ErrClosed` | The client was closed |

Network errors, 429, 502, 503 and 504 are retried with exponential backoff and full jitter, honouring `Retry-After` (at most 30 s), until `RetryTime` runs out. A context that ends stops the retries.

## Example

[`examples/heating-sim`](examples/heating-sim): the Go version of the Python heating simulator, five heat pumps publishing `heating.metrics` and `heating.events` so the console's App data charts can be checked.

## Tests

```bash
make sdk-go-test                 # gofmt, vet, go test -race; integration tests start the real data plane
make sdk-conformance SDKS=go     # the shared conformance cases
```
