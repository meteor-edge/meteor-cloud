# Device telemetry history

The console shows CPU, memory, temperature and load charts for every device (device page, **Overview** tab, **History**), for the last 1 hour, 6 hours, 24 hours, 7 days or 30 days. Disk stays on the **Live resources** meters as used percent, with free space when the agent reports bytes. The history lives in ClickHouse. PostgreSQL keeps only the latest snapshot (the **Live resources** meters), as before.

## Path

```text
meteorcli ── MQTT devices/<id>/metrics (every 60 s) ──▶ broker
                                                          │
                                       device-ingest (identity from the topic + device directory)
                                                          │
                                  NATS JetStream  telemetry.v1.<org>.<device>
                                                          │
                                          clickhouse-writer (batched, acked after insert)
                                                          │
                                  ClickHouse events  (stream = meteor.device.metrics)
                                                          │  materialized view
                                  ClickHouse device_metrics (one row per numeric key)
                                                          │
             data API  GET /internal/v1/organizations/{org}/devices/{device}/metrics  (ops port 8092)
                                                          │
             control plane  GET /api/v1/organizations/{org}/devices/{id}/telemetry?range=24h  (checks device.read)
                                                          │
                                                   console charts
```

Devices never reach NATS or ClickHouse. The console never reaches the data plane: the control plane authorizes the request (same permission as reading the device) and forwards it with the shared internal token.

## Storage

`device_metrics` is filled by a materialized view on `events`. Every numeric top-level key of a metrics payload becomes a row `(organization_id, device_id, name, ts, value)`, except disk: the writer keeps `disk_percent`, `disk_used_bytes` and `disk_total_bytes` from the first sample of each UTC day and drops those keys from later samples that day. CPU, memory, temperature, load and the other keys stay on every snapshot. The agent still sends disk every minute, so the live meter and disk alerts stay current. So:

- a newer agent that sends a new key (for example `load_1m`) is stored without a schema change;
- strings, `null`, objects and arrays are skipped; at most 160 keys of at most 64 characters per message are kept (enough for the system keys plus 20 apps);
- charts read a narrow table sorted by `(organization_id, device_id, name, ts)` and never parse JSON.

The table is a `ReplacingMergeTree` on `(organization_id, device_id, name, ts)`: a redelivered snapshot has the same time, so duplicates fold into one row. Until a merge has run, the chart query keeps one sample per time itself, so a duplicate does not skew avg or count. Every snapshot also gets a `_snapshot` row (value 1), whatever keys it holds: **Devices online** counts the devices with one per bucket.

Once an hour the retention job summarizes every finished hour into `device_metrics_1h`: min, max, sum and count per device, key and hour (average is sum / count). It re-reads the last 6 hours on every run, so snapshots up to 6 hours late are counted; later ones stay in `device_metrics` but are missing from the summary. Queries with buckets of whole hours (the console's 7- and 30-day charts and **Devices online**) read the summaries for hours already summarized and `device_metrics` for the rest, including the newest hour. Other buckets read `device_metrics` only.

Metrics are kept 30 days in `device_metrics`, hourly summaries 2 years in `device_metrics_1h`, and the raw JSON 7 days in `events` ([Data retention](operations.md#data-retention)).

At one message per minute a device produces about 1,440 events and 6,000 to 17,000 metric rows a day. With 25 keys that is about 110 KiB a day in `device_metrics` (Gorilla on values, DoubleDelta on times) and 190 KiB of JSON in `events`.

## Query API

Internal (ops listener, `X-Data-Plane-Internal-Token`):

```http
GET /internal/v1/organizations/{org}/devices/{device}/metrics
    ?start=2026-11-14T00:00:00Z&end=2026-11-14T12:00:00Z&bucket=15m
    &names=cpu_percent,memory_percent,temperature_c,load_1m
```

```json
{"organization_id": "...", "device_id": "...", "start": "...", "end": "...", "bucket_seconds": 900,
 "series": [{"name": "cpu_percent", "points": [{"t": "2026-11-14T00:00:00Z", "avg": 12.5, "min": 3, "max": 40, "count": 15}]}]}
```

Defaults: the last hour, `1m` buckets, the four metrics every agent sends. Up to 16 names; the bucket count is bounded by `DATAPLANE_QUERY_MAX_BUCKETS`. Buckets without samples are left out, so a gap means the device did not report. With `DATAPLANE_STORAGE=postgres` or `memory` the same endpoint works through the generic aggregate (slower, fine for small installations), but data only arrives there through the HTTP API; the device path writes to ClickHouse.

Console-facing (control plane): `GET /api/v1/organizations/{org}/devices/{id}/telemetry?range=1h|6h|24h|7d|30d`. The range picks the bucket: 1m, 5m, 15m, 1h, 6h. Without `DATA_PLANE_API_URL` and `DATA_PLANE_INTERNAL_TOKEN` it answers 503 `telemetry_unavailable` and the console says the feature is not enabled.

App data (numbers apps publish to their own streams, ClickHouse only), same permission and ranges:

- `GET /api/v1/organizations/{org}/devices/{id}/app-streams?range=7d` lists each app's streams and numeric fields seen in the range, with the app's current name (`Removed app` once it is deleted). `metrics` has a readable label, the unit and the newest value of each field.
- `GET /api/v1/organizations/{org}/devices/{id}/app-telemetry?application_id=<uuid>&stream=energy.metrics&fields=soc_percent,phases.l1&range=24h` answers like `/telemetry`, one series per field (up to 16).

A data plane on PostgreSQL answers 501 `data_plane_not_supported`.

## What the agent sends

| Key | Since | Meaning |
| --- | --- | --- |
| `cpu_percent` | all | Busy CPU over a 0.1 s sample |
| `memory_percent` | all | `MemTotal - MemAvailable` over `MemTotal` |
| `disk_percent` | all | Used space of `/`, as `df` shows it. History keeps one sample per UTC day |
| `temperature_c` | all | SoC temperature, `null` when the board has no sensor |
| `memory_used_bytes`, `memory_total_bytes` | 0.3.4 | Same reading in bytes |
| `disk_used_bytes`, `disk_total_bytes` | 0.3.4 | Same reading in bytes. History keeps one sample per UTC day; the live Disk meter shows free space from these |
| `load_1m`, `load_5m`, `load_15m` | 0.3.4 | Load average |
| `uptime_seconds` | 0.3.4 | Seconds since boot |

| `net_rx_bps`, `net_tx_bps` | 0.3.4 | Bytes per second over physical interfaces since the last report |
| `wifi_signal_dbm` | 0.3.4 | Wi-Fi signal level, when the device has Wi-Fi |
| `agent_errors` | 0.3.4 | Errors the agent logged since the last report |
| `app.<name>.cpu`, `.mem`, `.restarts`, `.up`, `.healthy`, `.health_ms` | 0.3.4 | Per Docker container; see [platform history](platform-history.md) |

Older agents keep working; the Load chart appears once a device runs 0.3.4. App lifecycle events, online/offline changes, deployment history and saved warnings are described in [platform history](platform-history.md).

## App data

Numbers that applications on devices publish to their own streams with the SDK (for example `energy.metrics` with `{"soc_percent": 87}`) get the same treatment in a separate table, `app_metrics`, filled by the view `app_metrics_mv` (ClickHouse only):

- Only events with a `device_id` and an `application_id`, on streams that do not start with `meteor.`.
- A series is application + stream + field. Fields are top-level keys and keys one level down (`phases.l1`). Booleans count as 1 and 0. Strings, arrays and deeper objects stay in `events` and are not charted.
- Keys must be `A-Z a-z 0-9 _ -`. At most 64 fields of at most 64 characters per event; extra fields are dropped, never the event.
- Two applications using the same stream name stay separate.
- The first start after upgrading (ClickHouse schema version 3) creates `app_metrics` and its view at once. App events stored before then are copied by the hourly retention job, a day at a time and resumed after a restart; until that ends, older points are missing from app charts. Upgrade every data API and `clickhouse-writer` together: a data plane from before version 3 can't chart app data on the new table, and the upgrade stops with an error if one keeps recreating the old table. `app_metrics` expires with the app events (`DATAPLANE_RETENTION_APP_DAYS`).
- Two events at the same time both count; a copy of the same event counts once. Only the first 128 keys of the payload and of each nested object are looked at.

```http
GET /internal/v1/organizations/{org}/devices/{device}/app-streams?since=2026-12-11T00:00:00Z
GET /internal/v1/organizations/{org}/devices/{device}/app-metrics
    ?application_id=<uuid>&stream=energy.metrics&fields=soc_percent,phases.l1
    &start=...&end=...&bucket=15m
GET /internal/v1/organizations/{org}/devices/{device}/app-metrics.csv
    ?application_id=<uuid>&stream=energy.metrics&fields=soc_percent,phases.l1&start=...&end=...
```

`app-streams` lists `{application_id, application, stream, fields, latest, more_fields, last_seen}` (`latest` is `{value, at}` for each of `fields`) seen since `since` (default 7 days, at most 90), most recent first, at most 20 streams of 128 fields (`more_streams` and `more_fields` count the rest). `app-metrics` answers like `metrics` above, one series per field, up to 16. With `DATAPLANE_STORAGE=postgres` or `memory` all three answer `501 not_supported`.

**Download** (`app-metrics.csv`, console *Download CSV*, control plane `GET /api/v1/organizations/{org}/devices/{id}/app-telemetry.csv?application_id&stream&fields&range`, or `&start&end` (RFC 3339 with a UTC offset) instead of `range`): the raw values, not buckets. Header row, then one row per event that sent at least one of the chosen fields, in time order: `time` (UTC, `2026-12-21 06:00:00.000000`), then one column per field (a field named `time` becomes `field_time`), empty where that event did not send the field. At most 31 days and 1,000,000 rows; more answers `413 too_many_rows` before any byte is sent. For whole streams on a schedule use [data exports](exports.md).

## Metric catalog

`metric_latest` (ClickHouse schema version 5) keeps one row per metric and device with its newest time and value, filled by a view on `device_metrics` and one on `app_metrics`. It answers "which metrics exist" without scanning the history:

```http
POST /internal/v1/organizations/{org}/metrics/catalog
{"device_ids": ["<uuid>"], "since": "2026-12-18T00:00:00Z", "search": "motor temp"}
```

- `since` defaults to 7 days ago and goes back at most 90 days. Every word of `search` must appear in the metric name, stream or application slug.
- `source` (`device` or `app`) and `application_id` narrow the list.
- `device_ids` is optional. The control plane sends the devices the caller may read when that is not the whole organization.
- After upgrading, devices that still report appear with their next message. The hourly retention job adds the metrics of the last 13 weeks once.
- A metric leaves the catalog when its newest value is older than the retention of its data (`DATAPLANE_RETENTION_METRICS_DAYS`, `DATAPLANE_RETENTION_APP_DAYS`).

## Several devices at once

Dashboard panels read several metrics on several devices with one request:

```http
POST /internal/v1/organizations/{org}/metrics/query
{"device_ids": ["<uuid>", "<uuid>"],
 "metrics": [{"source": "device", "name": "cpu_percent"},
             {"source": "app", "application_id": "<uuid>", "stream": "press.metrics", "name": "motor_temp_c"}],
 "start": "...", "end": "...", "bucket": "15m", "combine": false}

POST /internal/v1/organizations/{org}/metrics/latest
{"device_ids": ["<uuid>"], "metrics": [...], "since": "..."}
```

- `query` answers one series per metric and device that has data, at most 20 (devices times metrics). With `combine` it answers one series per metric over all devices: `avg` is the mean of the devices' averages, so a device that reports more often does not count more, and `min` and `max` are the lowest and highest value of any device, and `devices` is how many devices the bucket covers (`avg` times `devices` is their total). A device without values in a bucket counts with its last ones for up to an hour, at least one bucket; `count` holds only what was reported. For app metrics, a copy of an event that ClickHouse has not merged yet still counts here, in its device's average and in `count`; without `combine` it never does.
- `latest` answers the newest value of each metric on each device from `metric_latest`, leaving out values older than `since`. Its cost depends on the number of devices, not on the range. Like the catalog, it does not know app values stored more than 13 weeks before the upgrade to schema version 5. With `until` it answers the newest value before that time from the history; a device reading more than two days before `until` is the average of its last hour.
- `metrics/window` takes the same as `latest`, with a `since` at most 24 hours ago, and answers the first, last, average, lowest and highest value and the count since then. The rule form uses it to show what a rule would do now.
- Per-minute device metrics are deleted before their hourly summaries (`DATAPLANE_RETENTION_METRICS_DAYS`, `DATAPLANE_RETENTION_METRICS_1H_DAYS`). A `query` that starts before the minutes that are kept gets buckets of whole hours.
- `GET /internal/v1/metrics/retention` answers how many days are kept: `{"device_days": 730, "device_minute_days": 30, "app_days": 90}`, 0 for forever.

## Requirements

The history needs the NATS device path and ClickHouse: Compose profiles `nats` and `clickhouse` (plus `data-api`), Ansible `nats_enabled: true` and `dataplane_storage: clickhouse`, or Helm `nats.enabled`, `clickhouse.enabled` and `dataApi.enabled`. `make aws-up` turns those on when `services.mqtt.enabled` is true (the example configuration). Helm leaves them off. See [device event path](jetstream.md#deploy).
