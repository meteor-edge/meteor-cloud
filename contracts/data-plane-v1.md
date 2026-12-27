# Data plane protocol v1

The contract between applications (and SDKs) and the MeteorCloud application data plane (`src/data-plane/go`), and between the data plane and the control plane. The Python SDK (`sdk/python`) is one client of this contract. Machine-readable HTTP description: [`src/data-plane/go/api/openapi.yaml`](../src/data-plane/go/api/openapi.yaml).

Version 1 is identified by the `/v1` path prefix, the `meteor/v1/` topic prefix and `schema_version: 1` in the envelope. Additions (new optional fields, new endpoints) stay in v1. A change that would break an existing client gets a new version next to this one.

## Authentication

Every request carries the application token: `Authorization: Bearer mca_...`. The token is opaque. The data plane knows only its SHA-256 hash, which it receives from the control plane in the policy snapshot.

The token decides the identity of the caller. Nothing in a request body, query string or topic payload can change it:

| Field | Source |
| --- | --- |
| `organization_id`, `application_id`, `application` (slug) | the application the credential belongs to |
| `device_id` | the device the credential was issued for, or absent for a cloud credential |
| `environment` | set on the credential |
| permissions | the application's current permissions |

A revoked, expired or disabled credential stops working within one policy poll (5 seconds by default), including on open WebSocket connections.

## Streams and permissions

A stream name is 1 to 8 segments joined by dots, at most 128 characters in total. A segment is `[a-z0-9]` followed by up to 62 of `[a-z0-9_-]`. Names starting with `meteor.` are reserved for the platform.

A permission pattern is a stream name in which a segment may be `*` (exactly one segment) and the last segment may be `**` (one or more segments). A bare `**` is not allowed.

| Permission | Grants |
| --- | --- |
| `publish_any: bool` | publish to any stream that is not reserved. Every stored message still carries the credential's application and device |
| `publish: [patterns]` | publish to matching streams |
| `subscribe: [patterns]` | receive matching streams live. A subscription must be covered by one pattern |
| `read: [patterns]` | query history of matching streams |
| `receive_commands: bool` | be the target of commands |
| `send_commands: [application slugs]` | send commands to those applications in the same organization |

## Envelope

Every stored message has this shape. It is what queries and subscriptions return.

```json
{
  "id": "0193a1c2-...",
  "schema_version": 1,
  "kind": "telemetry",
  "type": "energy.metrics",
  "stream": "energy.metrics",
  "organization_id": "5fc1...",
  "application_id": "9a0e...",
  "application": "meter",
  "device_id": "f706...",
  "environment": "production",
  "time": "2026-11-11T10:00:00Z",
  "received_at": "2026-11-11T10:00:00.412Z",
  "seq": 42,
  "data": {"power": 1200, "voltage": 230}
}
```

| Field | Rule |
| --- | --- |
| `id` | Client supplied (1 to 64 of `A-Z a-z 0-9 . _ : -`) or generated (UUIDv7). Unique per organization: the idempotency key |
| `kind` | `telemetry`, `event` or `inference`. `lifecycle` is produced by the platform only |
| `type` | Free label up to 128 characters. Defaults to the stream name |
| `time` | When it happened. Defaults to `received_at`. Accepted from 30 days in the past to 5 minutes in the future |
| `received_at` | Set by the data plane |
| `seq` | Optional publisher sequence number, stored as given |
| `device_id`, `environment` | Omitted when empty |
| `data` | A JSON object, at most 64 KB. Keys and values are free-form (energy readings, nested phases, …). Rejected when not a single object, larger than the limit, or not storable as JSON text (for example `\u0000`); one rejected message does not fail the rest of the batch |

Ordering: events are ordered by `time`, then `id`. The data plane does not reorder or reject late data inside the accepted window.

## Delivery semantics

- **Accepted means persisted.** `POST /v1/messages` answers 200 only after every message marked `stored`, `accepted` or `duplicate` is durably written. `stored` means written to event storage. `accepted` means written to the durable message queue, from which storage, rules and export connectors read it; it is never lost, but can take a moment to appear in queries. This version of the service answers `stored`; deployments with a message queue answer `accepted`. Clients must treat both as success.
- **At least once, deduplicated.** A client that gets no answer retries with the same ids. The first write of an `(organization, id)` wins. A retry is reported as `duplicate` and stores nothing.
- **Backpressure, not loss.** A full ingestion queue answers `503 overloaded` with `Retry-After`. A storage failure answers `503 storage_unavailable`. In both cases nothing from the request may be assumed stored.
- **Live delivery follows storage** and is best effort: a subscriber gets an event after it was stored, at most once per connection. A subscriber that cannot keep up is disconnected with close code 4008 and can backfill from history.
- **MQTT publishers have no reply channel.** A message published over MQTT that cannot be accepted is written to the dead-letter table with a reason. The broker is acknowledged (QoS 1) only after the message is stored or dead-lettered.
- **Commands are at least once.** A command is redelivered with exponential backoff until the target acknowledges `received` or the command expires. Handlers must tolerate repeats.

## Thing messages (`meteor.thing/v1`)

Devices behind a gateway (Modbus, Zigbee, LoRaWAN, Wi-Fi sensors) reach the data API as ordinary messages whose `data` has one shared shape. The MeteorHub Bridge (`src/device-plane/bridge`) maps each protocol app's local MQTT messages to it and sends them with `POST /v1/messages`, so a new protocol needs no cloud change.

```json
{
  "id": "tb-7c1d0e...",
  "kind": "telemetry",
  "stream": "things.modbus.boiler-1-e493ff66",
  "time": "2026-12-23T10:00:00Z",
  "data": {
    "schema": "meteor.thing/v1",
    "thing": {"key": "modbus:Boiler 1", "protocol": "modbus", "source": "thingsboard-gateway", "name": "Boiler 1"},
    "values": {"temperature_c": 61.5, "pump_on": true},
    "units": {"temperature_c": "Cel"}
  }
}
```

| Field | Rule |
| --- | --- |
| `stream` | `things.<protocol>.<thing segment>`: one stream per thing, so the data pages, rules and exports work per thing. An id that already is a segment is used as it is, unless it ends in `-` and 8 hex characters. Any other id is lowercased, other characters become `-` and 8 hex characters of a hash of the exact id are added (`Boiler 1` becomes `boiler-1-e493ff66`), so two things never share a stream |
| `kind` | `telemetry` (readings) or `event` (`thing.connected`, `thing.disconnected`, `thing.attributes`, ...) in `type` |
| `id` | Derived from the gateway device, thing, kind, type, time and values, so a repeat is reported `duplicate`. A message without its own time gets the time it reached the bridge |
| `data.thing.key` | `<protocol>:<native id>`, unique on that gateway (Zigbee and LoRaWAN ids are unique worldwide) |
| `data.thing.protocol` | `[a-z][a-z0-9-]{0,30}`, for example `modbus`, `zigbee`, `lorawan`, `wifi` |
| `data.values` | Numbers, booleans, strings and nested objects. Lists are dropped |
| `data.units`, `quality`, `link`, `raw` | Optional: units per value, `good`/`bad`/`uncertain`, radio link details, the original payload |

The bridge also sends a `bridge.status` telemetry message (`kind: telemetry`) every minute (stream `bridge.status`): counts of received, spooled, uploaded, ignored, broken, rejected, expired and dropped messages, the spool size and whether the local broker is up.

## HTTP API

Base: the public listener (`:8082`). All bodies are JSON. Errors:

```json
{"error": {"code": "forbidden_stream", "message": "This application may not read stream \"billing.x\"."}}
```

| Status | Codes |
| --- | --- |
| 400 | `invalid_json`, `no_messages`, `invalid_stream`, `invalid_parameter`, `too_many_buckets`, `invalid_command` |
| 401 | `missing_credentials`, `invalid_credentials` |
| 403 | `forbidden_stream`, `forbidden_command` |
| 404 | `command_not_found`, `mqtt_not_enabled` |
| 413 | `batch_too_large`, `body_too_large` |
| 429 | `rate_limited` (per credential; `Retry-After`) |
| 503 | `overloaded`, `storage_unavailable`, `policy_unavailable`, `shutting_down` (`Retry-After`) |
| 504 | `query_timeout` |

### `GET /v1/whoami`

The identity and permissions of the token: `organization_id`, `application_id`, `application`, `environment`, `device_id` (null for cloud), `credential_id`, `expires_at`, `permissions`.

### `POST /v1/messages`

```json
{"messages": [
  {"id": "optional", "kind": "telemetry", "type": "optional", "stream": "energy.metrics",
   "time": "2026-11-11T10:00:00Z", "seq": 42, "data": {"power": 1200}}
]}
```

Up to 500 messages. Only `stream` and `data` are required. Response 200:

```json
{"results": [{"index": 0, "id": "0193...", "status": "stored"},
             {"index": 1, "id": "abc", "status": "rejected",
              "error": {"code": "forbidden_stream", "message": "..."}}],
 "accepted": 1, "rejected": 1}
```

`status` is `stored`, `accepted`, `duplicate` or `rejected` (see [Delivery semantics](#delivery-semantics)). Rejection codes: `invalid_stream`, `invalid_kind`, `invalid_id`, `invalid_payload`, `payload_too_large`, `invalid_timestamp`, `forbidden_stream`. One rejected message does not fail the others.

### `GET /v1/streams/{stream}/data`

Needs `read` on the stream. Results are always limited to the caller's organization.

| Parameter | Meaning |
| --- | --- |
| `start`, `end` | RFC 3339. `start` inclusive, `end` exclusive |
| `kind` | `telemetry`, `event` or `inference` |
| `device_id`, `application` | Only that publisher |
| `filter` | JSON object; keeps events whose `data` contains it, e.g. `{"severity":"warning"}` |
| `limit` | 1 to 1000, default 100 |
| `order` | `asc` (default) or `desc` |
| `cursor` | `next_cursor` of the previous page |
| `aggregate` | `avg`, `min`, `max`, `sum`, `count`. Switches to the aggregate response |
| `field` | Numeric field of `data` to aggregate; dots for nesting, at most 4 levels |
| `bucket` | Width: `30s`, `5m`, `1h`, `1d`. Default `1m`, minimum `1s` |

Raw response: `{"stream": "...", "events": [envelope...], "next_cursor": "..." | null}`.

Aggregate response: `{"stream", "aggregate": {"function", "field", "bucket_seconds"}, "start", "end", "buckets": [{"start", "value", "count"}]}`. Without `start` the window is the 24 hours before `end` (default now). A window may hold at most 5000 buckets. Every query has a server-side time limit (10 seconds by default).

### Commands

| Endpoint | Who | Does |
| --- | --- | --- |
| `POST /v1/commands` | needs `send_commands` for the target | Body `{application, name, payload?, device_id?, timeout_seconds?, expires_in_seconds?, max_attempts?, idempotency_key?}`. 202 with the command. The same `idempotency_key` returns the existing command |
| `GET /v1/commands/{id}` | issuer or target | The command |
| `GET /v1/commands/pending` | needs `receive_commands` | `{"commands": [...]}` not yet acknowledged; polling fallback for clients without a streaming connection |
| `POST /v1/commands/{id}/ack` | the target only | Body `{status, result?, error?}` with status `received`, `executing`, `succeeded` or `failed` |

Command object: `id, organization_id, application_id, application, device_id?, name, payload, state, issued_by, idempotency_key?, attempts, max_attempts, timeout_seconds, created_at, updated_at, expires_at, dispatched_at?, received_at?, completed_at?, result?, error?`.

State machine:

```
PENDING -> DISPATCHED -> RECEIVED -> EXECUTING -> SUCCEEDED
                                              \-> FAILED
any non-final state -> TIMEOUT
```

- `DISPATCHED` when handed to the transport. Redelivered (5 s, doubling to 60 s) until `received`.
- `TIMEOUT` when `expires_at` passes before `received`, when `max_attempts` (0 means unlimited) is used up, or when no result arrives within `timeout_seconds` after `received`.
- Acknowledgements may skip states (`succeeded` straight after delivery is valid). A final state never changes. Defaults: `timeout_seconds` 60, `expires_in_seconds` 3600.
- With `device_id`, only the instance of the application on that device may acknowledge. Without it, any instance may.
- A command is not delivered again once the service has recorded `received`. Until then it can arrive more than once (for example when the receipt itself is lost on the way), so handlers must tolerate repeats. The price of not redelivering after `received`: if the handler finished but its result cannot be reported within `timeout_seconds` (the application lost its connection for that long), the command ends in `TIMEOUT`. A sender treats `TIMEOUT` as "outcome unknown", not as "did not run".

### `POST /v1/mqtt/credentials`

Exchanges the token for a short-lived broker login for clients that speak MQTT directly. See [MQTT](#mqtt). Response: `{url, username, password, client_id, expires_at, topic_root, live_root, publish: [filters], subscribe: [filters]}`. Answers 404 `mqtt_not_enabled` when direct MQTT is not configured.

## Streaming: `GET /v1/stream` (WebSocket)

Upgrade with the same `Authorization` header. JSON text frames.

Client to server:

```json
{"op": "subscribe", "id": "s1", "stream": "energy.*", "kind": "telemetry", "device_id": "", "application": ""}
{"op": "unsubscribe", "id": "s1"}
{"op": "ping"}
```

Server to client:

```json
{"type": "ready", "identity": {...}}
{"type": "subscribed", "id": "s1"}
{"type": "unsubscribed", "id": "s1"}
{"type": "event", "subscription": "s1", "event": {envelope}}
{"type": "command", "command": {command}}
{"type": "error", "id": "s1", "code": "forbidden_stream", "message": "..."}
{"type": "pong"}
```

- `ready` is the first frame. Subscriptions are per connection: after a reconnect the client subscribes again.
- `kind`, `device_id` and `application` are optional filters. At most 64 subscriptions per connection.
- A connection whose application has `receive_commands` gets `command` frames: pending ones right after `ready`, then new ones. Acknowledge over HTTP.
- The server sends WebSocket pings every 25 seconds.
- Close codes: 4008 `slow_consumer`, 4401 `credential_revoked`, 1001 server shutting down (reconnect).
- When `DATAPLANE_LIFECYCLE_EVENTS` is on, `app.connected` and `app.disconnected` events are published on stream `meteor.lifecycle` (kind `lifecycle`), visible to applications granted `subscribe` on it.

## MQTT

The SDK does not use MQTT. It is offered for clients that already speak it. MQTT 5, TLS, QoS 1.

Login: `POST /v1/mqtt/credentials`, then connect with the returned `username` (`app_<credential id>`), `password` (a JWT, valid one hour by default) and `client_id`. The broker verifies the signature and enforces the topic list embedded in the token, so a client can reach nothing beyond the answer's `publish` and `subscribe` filters. Subscribe to exactly the filters in `subscribe`: a narrower or wider filter is refused, even one inside the permission. Use the returned `client_id`, or that value followed by `-` and a suffix of your own; any other client id is refused, so an application cannot take over a device's session. A retained publish is refused as well. A subscribe or publish outside the lists disconnects the client.

Topics (a stream's dots become topic levels; `*` becomes `+`, a trailing `**` becomes `+/#`):

| Topic | Direction | Payload |
| --- | --- | --- |
| `meteor/v1/orgs/{org}/apps/{app}/devices/{device or "cloud"}/telemetry/{stream levels}` | client publishes | `{"id"?, "type"?, "time"?, "seq"?, "data": {...}}` |
| `.../events/{stream levels}`, `.../inference/{stream levels}` | client publishes | same |
| `meteor/v1/orgs/{org}/live/{stream levels}` | client subscribes | envelope |
| `meteor/v1/orgs/{org}/apps/{app}/commands` and `.../devices/{device}/commands` | client subscribes | command |
| `meteor/v1/orgs/{org}/apps/{app}/devices/{device or "cloud"}/commands/ack` | client publishes | `{"command_id", "status", "result"?, "error"?}` |

Rules: organization, application and device come from the topic, which the broker restricts to the caller's own. No wildcard subscription reaches another organization or a stream outside the `subscribe` permission. Nothing is published retained: a command is never a retained message. The data plane itself consumes publishes through a shared subscription (`$share/meteor-dataplane/...`), so several replicas split the load.

Known limits of direct MQTT in v1 (the HTTP and WebSocket paths do not have them):

- It needs the EMQX broker (`MQTT_PROVIDER=emqx`), whose JWT authenticator checks the token. Mosquitto (the default) and VerneMQ refuse `app_` logins, so on those brokers applications use HTTP and WebSocket. The data plane's own broker connection works on every broker.
- Revocation is not immediate. The broker checks the token when the client connects, so a client that is already connected keeps its session until the token expires (`DATAPLANE_MQTT_TOKEN_TTL`, one hour by default), even after its credential is revoked or its permissions shrink. No new token is issued in that time. Shorten the TTL where that window matters.
- The data plane subscribes with a clean session. A message published while no replica is connected to the broker is not consumed, so at-least-once delivery on this path needs at least two replicas or a client that retries until the data is visible.
- Messages that arrive over MQTT carry no `environment`, because the broker does not tell the data plane which credential published them.

## Control plane integration

The data plane never calls the control plane while handling a message. It needs it for two things:

**Policy snapshot** (data plane pulls): `GET {CONTROL_PLANE_URL}/internal/data-plane/policy` with header `X-Data-Plane-Internal-Token`. Supports `If-None-Match` and answers 304.

```json
{"version": "33ecd1f4...", "generated_at": "...",
 "applications": [{"id", "organization_id", "slug", "permissions": {...}}],
 "credentials": [{"id", "organization_id", "application_id", "device_id" | null, "environment", "token_hash", "expires_at"}]}
```

Only enabled applications and usable credentials (not revoked, not expired, device not disabled) are listed. The data plane polls every 5 seconds, serves from the last snapshot while the control plane is unreachable, and refuses all credentials once the snapshot is older than `DATAPLANE_POLICY_MAX_STALE` (24 hours).

**Operator commands** (control plane pushes, ops listener `:8092`, same shared token header): `POST /internal/v1/commands` with `{organization_id, application_id, issued_by, name, payload, device_id?, ...}` and `GET /internal/v1/organizations/{org}/commands/{id}`.

**Device telemetry history** (control plane reads, ops listener, same header): `GET /internal/v1/organizations/{org}/devices/{device}/metrics?start&end&bucket&names` answers bucketed `{name, points: [{t, avg, min, max, count}]}` series of the device's `meteor.device.metrics` stream. Details: [device telemetry](../docs/data-plane/device-telemetry.md).

**App data charts** (same listener and header): `GET /internal/v1/organizations/{org}/devices/{device}/app-streams?since` lists the application streams and numeric fields a device sent, with the newest value of each field (`latest`: `{value, at}` in the order of `fields`); `GET /internal/v1/organizations/{org}/devices/{device}/app-metrics?application_id&stream&fields&start&end&bucket` answers the same series shape per field; `GET .../app-metrics.csv?application_id&stream&fields&start&end` answers the raw values as CSV (`time` then one column per field, one row per event with at least one of the fields; at most 31 days, `413 too_many_rows` past 1,000,000 rows). ClickHouse only (`501 not_supported` otherwise). Details: [device telemetry](../docs/data-plane/device-telemetry.md#app-data).

**Metric catalog** (same listener and header): `POST /internal/v1/organizations/{org}/metrics/catalog` with `{device_ids?, since?, search?, source?, application_id?}` lists the numbers the organization's devices report, device readings and app fields alike: `{metrics: [{source: "device"|"app", application_id, application, stream, name, devices, last_seen}], more}`, those on most devices first, at most 2000. Without `device_ids` (at most 5000) it covers every device; an empty list covers none. ClickHouse only. Details: [device telemetry](../docs/data-plane/device-telemetry.md#metric-catalog).

**Metric queries** (same listener and header, for dashboards): both name `device_ids` (at most 5000) and `metrics` (1 to 8 of `{source, application_id, stream, name}` as the catalog lists them; a device metric whose name is not 1 to 64 of `A-Z a-z 0-9 _ . : ~ -` is listed but cannot be queried). `POST /internal/v1/organizations/{org}/metrics/query` adds `start`, `end`, `bucket` and `combine`, and answers `{start, end, bucket_seconds, series: [{metric, device_id, points}]}`; `metric` is the index in the request, and combined points carry `devices`, how many the bucket covers: a device without values in it counts with its last ones for up to an hour, at least one bucket. Devices times metrics is at most 20 (`400 too_many_series`), unless `combine` answers one series per metric over all devices (`device_id` is `""`). `POST /internal/v1/organizations/{org}/metrics/latest` adds `since` and answers `{values: [{metric, device_id, value, at}]}`; with the optional `until` it is the newest value before that time. `POST /internal/v1/organizations/{org}/metrics/window` takes the same with a `since` at most 24 hours ago and answers `{values: [{metric, device_id, first, last, first_at, last_at, avg, min, max, count}]}` over the raw values since then. When `start` is older than the per-minute device metrics that are kept, `query` rounds the bucket up to whole hours (`bucket_seconds` tells). `GET /internal/v1/metrics/retention` answers `{device_days, device_minute_days, app_days}`, 0 for forever. ClickHouse only.

**Platform history** (ops listener, same header): `POST /internal/v1/events` stores control-plane events (only `meteor.deployments`; ids are outbox ids, so retries are stored once); `GET /internal/v1/organizations/{org}/events?stream=meteor.*&device_id&start&end&order&limit&cursor&filter&q&previous=1` reads a platform stream; `GET /internal/v1/organizations/{org}/devices/online?start&end&bucket` counts distinct devices with metrics per bucket. Devices publish app lifecycle events and journal warnings on `devices/<id>/events`; events of type `log` are stored in `meteor.device.logs`. Details: [platform history](../docs/data-plane/platform-history.md).

**Agent credential minting** (device agent to control plane): `POST /api/v1/agent/applications/credentials` with the device token and `{"workload_key": "..."}`. Answers a device-scoped token only when the device's desired release for that workload is bound to an application: `{token, credential_id, expires_at, refresh_after, endpoint, application, application_id, organization_id, device_id, environment}`.

**Data exports** (export-worker and control plane). Every call carries `X-Export-Worker-Token` (`EXPORT_WORKER_TOKEN`), a secret only these two share: the snapshot holds customers' bucket keys, so `DATA_PLANE_INTERNAL_TOKEN` does not open it. The worker pulls `GET {CONTROL_PLANE_URL}/internal/exports/snapshot` (`If-None-Match` answers 304): the running exports (state `active` or `failing`) with their destination, keys included:

```json
{"version": "...", "generated_at": "...",
 "exports": [{"id", "organization_id", "destination_id", "application_ids": [], "streams": [], "schedule": "hourly" | "daily",
              "state", "start_at", "exported_until" | null, "generation", "format": "parquet" | "csv",
              "columns": [{"name", "path", "type", "hash"}], "include_data", "hash_salt",
              "destination": {"endpoint_url", "region", "bucket", "prefix", "path_style", "access_key_id", "secret_access_key"}}],
 "holds": [{"id", "since"}]}
```

`holds` are running exports the worker cannot run now (their stored key is unreadable); retention still waits for what they have not written.

After each finished window it reports `POST /internal/exports/{id}/progress` with `{exported_until, rows, bytes, files, generation}` (the watermark only moves forward; a failing export becomes active again; a report whose `generation` is not the export's current one is ignored, because a re-export, or a change of destination, applications or streams, raised it). After every pass the worker records in ClickHouse (`export_hold`) the oldest point a running export has not written; retention keeps app events received from then on, up to `DATAPLANE_EXPORT_DELETE_GRACE_DAYS` past their period, and after a failed one `POST /internal/exports/{id}/failure` with `{error}` (an active export becomes failing). The control plane tests a bucket before saving it with `POST {EXPORT_WORKER_URL}/internal/exports/test-destination` and `{organization_id, destination: {...}}`, answered `{ok, error}` (a short error, no response bodies). The worker connects only to public addresses unless the operator allows private ones (`EXPORT_ALLOW_PRIVATE_ENDPOINTS`, for an on-premises store or MinIO in development), checked when it dials, without redirects. Details: [data exports](../docs/data-plane/exports.md).
