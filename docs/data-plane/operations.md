# Operating the data plane

The data API is one stateless Go binary (`meteorcloud/data-api` image, source `src/data-plane/go`). It needs ClickHouse for the data, PostgreSQL for commands, the control plane's policy endpoint and, for more than one replica, an MQTT broker (direct MQTT clients need EMQX).

## Run

| Where | How |
| --- | --- |
| Laptop | `make dev` with `data-api` and `clickhouse` in `COMPOSE_PROFILES` (the default in `.env.example`). API on `http://localhost:8082` |
| Production Compose | Add `data-api` and `clickhouse` to `COMPOSE_PROFILES`, set the secrets below, including `CLICKHOUSE_PASSWORD`. Traefik routes `https://<domain>/v1/...` to it, so `DATA_PLANE_PUBLIC_URL=https://<domain>` |
| Ansible (`make up`) | The data API, ClickHouse and the NATS device path are on, so device charts, app data, history and alert rules work. They need about 1 GB of memory. An install from before this default gets them with the next `make up`, and its stored events move to ClickHouse. A playbook of your own: `data_api_enabled`, `dataplane_storage: clickhouse`, `nats_enabled` (role defaults are off) |
| `make aws-up` | With `services.mqtt.enabled` (the example), the installer sets `data_api_enabled`, `nats_enabled`, and `dataplane_storage: clickhouse`. Passwords come from `ensure-platform-secrets.sh` |
| Kubernetes (Helm) | `dataApi.enabled=true` (on in `values-dev.yaml`). Storage is `postgres` or `memory` today; the chart does not deploy ClickHouse yet |
| Standalone | Run the binary anywhere it can reach ClickHouse (or PostgreSQL), PostgreSQL for commands, and the control plane |

Two listeners:

| Port | For | Expose |
| --- | --- | --- |
| `8082` (`DATAPLANE_HTTP_ADDR`) | Applications: `/v1/*`, `/healthz` | Publicly, behind TLS |
| `8092` (`DATAPLANE_OPS_ADDR`) | `/metrics`, `/readyz`, `/internal/v1/*` (control plane) | Never. Internal network only |

## Settings

Shared with the control plane:

| Variable | Where | Meaning |
| --- | --- | --- |
| `DATA_PLANE_INTERNAL_TOKEN` | both | Shared secret for the policy feed and operator commands. **No default: while it is empty the control plane refuses every policy request and the data API does not start** |
| `DATA_PLANE_API_URL` | control plane | The data API's ops listener, e.g. `http://data-api:8092`. Empty disables operator commands |
| `DATA_PLANE_PUBLIC_URL` | control plane | Address handed to applications as `METEORCLOUD_ENDPOINT`. Devices must be able to reach it |
| `APP_CREDENTIAL_TTL_HOURS` | control plane | Lifetime of tokens issued to deployed workloads (default 168) |

Data API. Any secret can instead be read from a file by setting `<NAME>_FILE`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CONTROL_PLANE_URL` | required | Where to pull the policy from |
| `DATAPLANE_STORAGE` | `postgres` | `clickhouse`: data in ClickHouse, commands in PostgreSQL. `postgres`: everything in PostgreSQL (Compose fallback when unset). `memory` for development: data is lost on restart. New Compose installs set `clickhouse` in `.env.example` |
| `DATAPLANE_CLICKHOUSE_URL` | required with `clickhouse` | HTTP address of ClickHouse, for example `http://clickhouse:8123`. Use `https://` when it is not on a private network |
| `DATAPLANE_CLICKHOUSE_DATABASE`, `DATAPLANE_CLICKHOUSE_USER`, `DATAPLANE_CLICKHOUSE_PASSWORD` | `meteorcloud`, `default`, empty | Login and database. The database and the `events` table are created at start. The password can come from a file with `DATAPLANE_CLICKHOUSE_PASSWORD_FILE` |
| `DATAPLANE_CLICKHOUSE_ASYNC_INSERT` | `true` | Let ClickHouse group small inserts. A publish is still confirmed only after the flush |
| `DATAPLANE_DATABASE_URL` | required | PostgreSQL URL for commands and dead letters. Tables live in schema `dataplane`; migrations run at start |
| `DATAPLANE_BUS` | `mqtt` | `memory` for a single replica without a broker |
| `DATAPLANE_APP_EVENTS_NATS` | `false` | `true`: application events from devices also go to NATS JetStream for the rule engine, with a PostgreSQL outbox during NATS outages. Needs `NATS_URL` and `NATS_DATAAPI_USER`/`NATS_DATAAPI_PASSWORD` ([JetStream](jetstream.md#app-events)) |
| `DATAPLANE_MQTT_URL` | required with `mqtt` | e.g. `mqtts://mqtt-broker:8883` |
| `MQTT_PLATFORM_USERNAME`, `MQTT_PLATFORM_PASSWORD`, `MQTT_CA_CERT_PATH` | | The platform's broker login, same as the control plane |
| `DATAPLANE_MQTT_JWT_SECRET` | empty | 32+ characters. Enables `POST /v1/mqtt/credentials`. Direct MQTT works only with `MQTT_PROVIDER=emqx`: EMQX must verify with the same value (`EMQX_AUTHENTICATION__2__ENABLE=true`, `EMQX_AUTHENTICATION__2__SECRET`). In Compose the broker refuses to start when `DATAPLANE_MQTT_ENABLED=true` and this is missing |
| `DATAPLANE_MQTT_PUBLIC_URL` | | Broker address given to MQTT clients |
| `DATAPLANE_MQTT_TOKEN_TTL` | `1h` | Lifetime of an MQTT login |
| `DATAPLANE_POLICY_INTERVAL` | `5s` | How often the policy is pulled. Usual upper bound for a revocation when the control plane is reachable; if it is down, the last snapshot can be used until `DATAPLANE_POLICY_MAX_STALE`. Direct MQTT sessions last until the broker token expires |
| `DATAPLANE_POLICY_MAX_STALE` | `24h` | Refuse all credentials when the control plane has been unreachable this long |
| `DATAPLANE_MAX_PAYLOAD_BYTES` | `65536` | Largest `data` of one message |
| `DATAPLANE_MAX_BATCH` | `500` | Messages per publish request |
| `DATAPLANE_QUEUE_SIZE` | `10000` | Bounded ingestion queue. Full means `503 overloaded` |
| `DATAPLANE_INGEST_WORKERS` | `4` | Parallel batch writers |
| `DATAPLANE_RATE_LIMIT_PER_SECOND`, `DATAPLANE_RATE_LIMIT_BURST` | `200`, `1000` | Default per application instance (one app on one device; an app's cloud credentials share one), counted in messages, over HTTP and MQTT together. An application's own `rate_limit` replaces it. 0 turns the default off |
| `DATAPLANE_ORG_RATE_LIMIT_PER_SECOND`, `DATAPLANE_ORG_RATE_LIMIT_BURST` | `0`, `0` | Ceiling per organization over all its applications. 0 means none. Burst 0 means the per-second value |
| `DATAPLANE_QUERY_MAX_LIMIT`, `DATAPLANE_QUERY_MAX_BUCKETS`, `DATAPLANE_QUERY_TIMEOUT` | `1000`, `5000`, `10s` | Bounds for history queries |
| `DATAPLANE_MAX_EVENT_AGE`, `DATAPLANE_MAX_FUTURE_SKEW` | `720h`, `5m` | Accepted window for a message's `time` |
| `DATAPLANE_RETENTION_*_DAYS` | see below | How long each kind of data is kept ([Data retention](#data-retention)) |
| `DATAPLANE_COMMAND_ACK_TIMEOUT` | `5s` | First wait before a command is redelivered |
| `DATAPLANE_LIFECYCLE_EVENTS` | `true` | Publish `app.connected` / `app.disconnected` on `meteor.lifecycle` |
| `DATAPLANE_WS_ALLOWED_ORIGINS` | none | Browser origins allowed to open the WebSocket. Empty allows same-origin and non-browser clients only |
| `DATAPLANE_SHUTDOWN_TIMEOUT` | `20s` | Time to drain on SIGTERM |
| `LOG_FORMAT`, `LOG_LEVEL` | `json`, `info` | |

## Data retention

Stored data is deleted after a period that depends on what it is. The data API checks once an hour; every setting is a number of days, and `0` keeps that kind of data forever.

| Setting | Default | What |
| --- | --- | --- |
| `DATAPLANE_RETENTION_METRICS_DAYS` | `30` | Device metrics (`device_metrics`): CPU, memory, temperature, load, network, Wi-Fi, per-app every minute; disk once per UTC day. The console's charts and **Devices online** go back 30 days |
| `DATAPLANE_RETENTION_METRICS_1H_DAYS` | `730` | Hourly summaries of device metrics (`device_metrics_1h`): min, max, sum and count per device, key and hour ([Device telemetry](device-telemetry.md#storage)). ClickHouse only |
| `DATAPLANE_RETENTION_METRIC_SNAPSHOTS_DAYS` | `7` | The agent's raw metrics JSON (`meteor.device.metrics` in `events`). ClickHouse only: the values are also in `device_metrics`. A device's **Apps** table reads the latest snapshot, so a device silent for longer shows no app readings. With PostgreSQL storage, metrics follow `METRICS_DAYS` |
| `DATAPLANE_RETENTION_DEVICE_LOGS_DAYS` | `30` | Journal warnings from devices (`meteor.device.logs`) |
| `DATAPLANE_RETENTION_HISTORY_DAYS` | `365` | What happened to devices and deployments: online/offline (`meteor.device.status`), app lifecycle (`meteor.device.events`), deployment status (`meteor.deployments`), workload health (`meteor.software`) |
| `DATAPLANE_RETENTION_APP_DAYS` | `90` | Everything else: what applications send, the numbers charted from it (`app_metrics`), and their connect/disconnect (`meteor.lifecycle`) |
| `DATAPLANE_EXPORT_DELETE_GRACE_DAYS` | `7` | With [data exports](exports.md): app events a running export has not written yet are kept up to this much longer. Past it they go anyway (`retention_export_dropped_partitions_total`, a warning in the log) |

Set them in `.env` (Compose), `retention.*` (Helm, `retention.exportGraceDays` for the grace) or `dataplane_retention` (Ansible, `dataplane_export_delete_grace_days` for the grace); the data API and `clickhouse-writer` read the same settings. The old single `DATAPLANE_RETENTION_DAYS` is refused at startup; replace it with the settings above.

- **When:** ClickHouse keeps data in weekly partitions and drops a whole week once its newest day is past the period, so data stays up to 7 days longer than the setting. Hourly summaries are kept in monthly partitions (up to a month longer). PostgreSQL deletes row by row (10,000 rows per statement).
- **Hourly summaries first:** each run summarizes finished hours before it deletes, and a week of per-minute metrics is dropped only once all its hours are summarized. If summarizing fails (logged; `retention_rollup_lag_seconds` grows), per-minute metrics are kept until it works again; other kinds are still deleted.
- **Changing a setting** takes effect about a minute after the service restarts (first run), then hourly. Lowering one deletes the older data for good; raising one keeps new data longer but does not bring deleted data back.
- **Who deletes:** the data API (its store) and `clickhouse-writer` (ClickHouse), each once an hour. Running both on ClickHouse is harmless: a partition is dropped once.
- **First start after upgrading** a ClickHouse database: the first of the data API and `clickhouse-writer` to start copies `events` and `device_metrics` into the new layout and swaps them in; the other waits. It takes about as long as copying the tables. If that process dies, another takes over within two minutes. `device_metrics_1h` starts empty; the first run (a minute after start) summarizes every per-minute row still kept, one day per statement.

Not covered by these settings:

| Store | Kept |
| --- | --- |
| JetStream `METEOR_DEVICE` (a buffer, not a store) | 7 days or 10 GB, whichever comes first (`NATS_STREAM_MAX_AGE`, `NATS_STREAM_MAX_BYTES`, [JetStream](jetstream.md)) |
| Control-plane history outbox | Rows older than 7 days are dropped while the data API is unreachable ([Platform history](platform-history.md#deployment-history-control-plane-outbox)) |
| Loki, Prometheus | 7 days; 15 days or 5 GB ([Observability](../observability.md)) |
| PostgreSQL backups | 7 days ([Backups](../backups.md)) |

Size: with 25 metric keys per snapshot, a device takes about 110 KiB a day in `device_metrics` and 190 KiB a day of snapshots in `events` (measured on ClickHouse 25.8). Hourly summaries take about 5 KiB a day per device. 100,000 devices with the defaults peak at about 1 TB, plus about 0.35 TB of hourly summaries after two years, history and application data.

## Health and metrics

- `GET :8082/healthz` the process is up.
- `GET :8092/readyz` 200 only when the policy is loaded and fresh, storage answers and the transport is connected. The body names the failing check. This is the container health check (`dataplane healthcheck`).
- `GET :8092/metrics` Prometheus, prefix `meteorcloud_dataplane_`.

| Metric | Watch for |
| --- | --- |
| `messages_received_total{source}`, `messages_processed_total`, `messages_rejected_total{source,reason}` | Throughput; a rising `reason="overloaded"` or `forbidden_stream` |
| `ingest_queue_depth` / `ingest_queue_capacity` | Sustained above 80 %: storage is the bottleneck |
| `ingest_latency_seconds`, `storage_write_seconds` | Time from receipt to durable storage |
| `storage_errors_total{op}` | Any increase |
| `dead_letters_total{reason}` | MQTT messages that could not be accepted. Inspect `dataplane.dead_letters` |
| `live_connections`, `live_subscriptions`, `live_delivered_total`, `live_dropped_connections_total{reason}` | `slow_consumer` drops mean a subscriber cannot keep up |
| `failed_deliveries_total`, `bus_connected`, `bus_reconnects_total` | Transport health |
| `commands_total{state}`, `command_redeliveries_total`, `command_dispatcher_lag_seconds` | Commands timing out or being redelivered often: the target is offline or slow |
| `policy_last_success_timestamp_seconds`, `policy_syncs_total{result}`, `policy_credentials` | Policy older than a minute: the control plane is unreachable |
| `auth_failures_total`, `rate_limited_total` | Bad tokens, clients exceeding their rate |
| `http_requests_total{route,method,status}`, `http_request_duration_seconds` | API health |
| `retention_runs_total{result}`, `retention_deleted_rows_total{class}`, `retention_dropped_partitions_total{class}`, `retention_oldest_data_age_seconds{class}`, `retention_rollup_lag_seconds` | `result="error"`; oldest data much older than its period means deletion is not running; rollup lag above 2 hours means hourly summaries are not being written (also on `clickhouse-writer`) |

Suggested alerts: `bus_connected == 0` for 2 minutes; `time() - policy_last_success_timestamp_seconds > 300`; `ingest_queue_depth / ingest_queue_capacity > 0.8` for 5 minutes; any increase of `storage_errors_total` or `dead_letters_total{reason="storage_unavailable"}`.

Logs are JSON lines on stdout. Tokens, credentials and message payloads are never logged; identifiers (organization, application, stream, command id) are.

## Security

- **Identity from the token only.** Organization, application, device and environment are taken from the credential. Request bodies and MQTT payloads cannot override them.
- **Identity from the token.** Organization, application and device come from the credential, never the message, so data is always attributed to who sent it. New applications may publish to any non-reserved stream (`publish_any`); reading, live subscriptions and sending commands still need explicit grants, and patterns cannot grant everything (`**` alone is refused).
- **Tenant isolation.** Every storage query and every live match is bound to the caller's organization. Command targets are resolved inside the sender's organization.
- **Tokens.** Opaque, 256 bits of randomness, only the SHA-256 hash is stored. They expire, can be rotated and revoked. When the control plane is reachable, revocation reaches HTTP/WebSocket clients within one policy poll (`DATAPLANE_POLICY_INTERVAL`). If the control plane is unreachable, the data plane keeps serving from its last snapshot until `DATAPLANE_POLICY_MAX_STALE`, then refuses all credentials. Direct MQTT is a further exception: a connected MQTT client keeps its session until its broker token expires (`DATAPLANE_MQTT_TOKEN_TTL`); see the known limits in the [contract](../../contracts/data-plane-v1.md#mqtt).
- **Fail closed.** No policy, or a policy older than `DATAPLANE_POLICY_MAX_STALE`, means every request is refused.
- **TLS.** Terminate TLS in front of port 8082 (Traefik or your ingress). The broker connection is TLS with the platform CA. Use `https://` for `DATA_PLANE_PUBLIC_URL` in production: the token travels in a header.
- **Secrets.** `DATA_PLANE_INTERNAL_TOKEN`, `DATAPLANE_MQTT_JWT_SECRET`, the database URL and the broker password come from the environment or `_FILE` variants, never from images or committed files. The values in `.env.example` are for local development only.
- **MQTT.** Application logins are short-lived signed tokens with their topic list inside. No application wildcard can cross an organization, commands are never retained, and a client that steps outside its topics is disconnected.
- **Limits.** Payload size, batch size, per-credential rate, query rows, buckets and time are all bounded.
- **On devices.** The token file sits in a root-only directory and is mounted read-only into the one container that is bound to the application.

## Scaling

- Run several replicas behind a load balancer with `DATAPLANE_BUS=mqtt`. Replicas share nothing but ClickHouse, PostgreSQL and the broker. WebSocket connections can land on any replica.
- The command sweeper claims work with row locks, so replicas do not deliver the same redelivery twice.
- MQTT ingestion uses a shared subscription, so the broker splits publishes between replicas.
- ClickHouse takes the write load. It needs about 1 GB of memory even when idle; on a very small server use `DATAPLANE_STORAGE=postgres` and leave the `clickhouse` profile off. After a switch from PostgreSQL to ClickHouse the data API moves the stored events over in the background, oldest first, and deletes each batch from PostgreSQL once ClickHouse has it (`moved stored events` in its log). Turn on a data export of older data only after that, or use **Re-export** for the hours it wrote before: it does not see events that are still in PostgreSQL. Switching back does not move them back.
- An id is checked before it is stored, so a repeated publish stores nothing twice. Two replicas that receive the same id in the same instant can both store it.
- First limits you will meet: one ClickHouse server (add replicas or use a managed ClickHouse through `DATAPLANE_CLICKHOUSE_URL`) and the bundled broker being a single node (see [licensing](../licensing.md)).
- Kafka is not part of the design. Add it when several independent consumers must replay the same stream, or when ingestion must outlive long storage outages. The ingestion pipeline is the place to put it.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| Data API exits at start with `DATA_PLANE_INTERNAL_TOKEN is required` | Set the same value on the control plane and the data API |
| `/readyz` says `policy: ...` | The control plane is unreachable or the internal token differs. `curl -H "X-Data-Plane-Internal-Token: ..." $CONTROL_PLANE_URL/internal/data-plane/policy` must answer 200 |
| `/readyz` says `transport: not connected` | Broker address, CA or platform password. The log shows each attempt |
| SDK: `AuthenticationError invalid_credentials` | Token expired, revoked, application disabled, or wrong endpoint. A token created seconds ago needs one policy poll; the SDK retries that by itself |
| SDK: `PublishError forbidden_stream` | The stream is reserved (`meteor.*`) or the application's stream limits do not cover it; the message lists what it may publish. To allow any stream, send its current `permissions` back with `publish_any: true` to `PATCH /applications/{id}` ([permissions](applications.md#permissions)) |
| SDK: `ConfigurationError` about the token file | The container is not bound to an application, or runs outside MeteorCloud without `METEORCLOUD_TOKEN_FILE` |
| Workload failed with "no data plane address" | Set `DATA_PLANE_PUBLIC_URL` on the control plane, or `METEORCLOUD_ENDPOINT` in the workload env |
| Workload failed with "Could not obtain application credentials" | The application named in the spec does not exist or is disabled |
| SDK cannot reach `data-api` | The device agent release must include `sdkproxy`. Containers need `data-api:host-gateway` |
| `503 overloaded` | Ingestion queue full. Check storage latency; the SDK retries |
| Subscriber misses events | It was disconnected (`slow_consumer` or network). Live delivery is not replayed: read the gap with `query` |
| Command stays `DISPATCHED`, then `TIMEOUT` | The target application is not connected, has no handler running, or lacks `receive_commands` |
| MQTT client is disconnected right after subscribing | The topic is outside the login's `subscribe` list. EMQX disconnects on a denied action |
| MQTT publishes do not show up in history | Look in `dataplane.dead_letters`: the reason column says why |
