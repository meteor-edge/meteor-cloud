# Data exports

An organization can export what its applications send (app SDK data) to **Parquet files in its own S3-compatible bucket**, hourly or daily. Analysts load or query the files in any warehouse or query engine, and data scientists train models on them. Exports are off until an owner or admin turns one on.

Status: the control-plane API, the `export-worker`, retention that waits for exports, re-export and the console page are in place. Typed columns and hashed (PII) fields are in place. Loading guides follow (issue #271).

## Set up an export (console)

**Settings → Data export** (owners and admins; other members see the exports read-only). Add a bucket (**Test connection** first, then **Save bucket**), then **Create an export**: bucket, every hour or day, optional start time, streams and applications. Each export shows its state, how far it got, rows, files and size, and the bucket's error when it fails. **Pause**, **Switch on**, **Delete** and **Re-export** from a time are on the same row. Times in the form are in your browser's time zone; windows are cut in UTC.

## Set up an export (API)

Owners and admins (`export.manage`) manage exports; every member with `export.read` (all system roles) sees them. `EXPORT_WORKER_URL` must point at the export-worker and `EXPORT_WORKER_TOKEN` must be set to the same random value on both. When either is not set, `GET /api/v1/organizations/{org}/exports/capabilities` answers `{"available": false}` and saving a destination answers 503. `available` does not check the worker: when testing or saving a bucket, a worker that rejects the token answers 502 (`export_worker_error`) and one that cannot be reached answers 503 (`export_worker_unreachable`).

1. **Destination** (the bucket). The worker writes and deletes a small check object first; the destination is saved only when that works. The secret key is sealed and never returned.

   ```http
   POST /api/v1/organizations/{org}/export-destinations
   {"name": "data-lake", "endpoint_url": "https://s3.eu-central-1.amazonaws.com", "region": "eu-central-1",
    "bucket": "acme-iot", "prefix": "meteorcloud", "path_style": false,
    "access_key_id": "AKIA...", "secret_access_key": "..."}
   ```

   `POST .../export-destinations/test` tests the same body without saving; `POST .../export-destinations/{id}/test` tests a saved one again. MinIO, Ceph and most self-hosted stores need `"path_style": true`.

2. **Export** (what and how often). `application_ids` and `streams` (patterns such as `sensors.**`) narrow it; empty means everything. `start_at` in the past backfills what is still stored.

   ```http
   POST /api/v1/organizations/{org}/exports
   {"name": "hourly-all", "destination_id": "...", "schedule": "hourly", "streams": [], "activate": true}
   ```

3. **Control it:** `POST .../exports/{id}/activate` (draft or paused to active), `POST .../exports/{id}/pause`, `PATCH .../exports/{id}`, `DELETE .../exports/{id}`. Files already in the bucket stay there. A destination in use cannot be deleted.

4. **Re-export** (after fixing data, or to fill a bucket that lost files): `POST .../exports/{id}/reexport` with `{"from": "2026-12-01T00:00:00Z"}` moves `exported_until` back; the worker writes every window from then on again, replacing those files (same names). `from` must be after `start_at` and before `exported_until`. Windows older than app retention are written with what is left (`"complete": false`). If a stream had more files in a window before, the extra old part files stay; the window's manifest lists the current ones.

States: `draft` (saved, not running), `active`, `paused`, `failing` (the last window failed; `last_error` says why, and the worker keeps retrying). `exported_until`, `rows_total`, `bytes_total` and `files_total` show progress. Every change is in the audit log.

## Run the export-worker (operators)

The `export-worker` binary is in the data-api image. It needs ClickHouse (it reads app data there) and a token shared only with the control plane.

- **Compose:** set `EXPORT_WORKER_TOKEN` (random, 32+ characters) and `EXPORT_WORKER_URL=http://export-worker:8096` in `.env`, then start with the `export` profile (`COMPOSE_PROFILES=...,export`).
- **Helm:** `exports.enabled: true` with `clickhouse.enabled` or `clickhouse.external.url`. The chart generates the token and sets `EXPORT_WORKER_URL`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `EXPORT_CLOSE_DELAY` | `15m` | A window is exported this long after it ends, so late events land in it |
| `EXPORT_CONCURRENCY` | `2` | Exports worked on at the same time |
| `EXPORT_MAX_WINDOWS_PER_PASS` | `24` | Windows per export per pass (backfills catch up over several passes) |
| `EXPORT_ROWS_PER_FILE` | `1000000` | Rows per Parquet file |
| `EXPORT_POLL_INTERVAL` | `30s` | How often the worker reads the export list |
| `EXPORT_RETRY_MIN` / `EXPORT_RETRY_MAX` | `1m` / `1h` | Backoff after a failed window |
| `EXPORT_PART_SIZE_MIB` | `16` | Multipart upload part size (5 to 512) |
| `EXPORT_ALLOW_PRIVATE_ENDPOINTS` | `false` | Allow buckets on private or loopback addresses and plain `http://` endpoints (LAN installs, MinIO for tests); otherwise endpoints must use `https://`, except ones inside `EXPORT_ALLOW_CIDRS` |
| `EXPORT_ALLOW_CIDRS` | empty | Or allow only these private ranges, comma separated |

Metrics on `:8096/metrics` (no organization labels): `meteorcloud_export_windows_total`, `_rows_total`, `_bytes_total`, `_files_total`, `_running`, `_max_overdue_seconds` (how long the oldest due window has waited; 0 when up to date), `_snapshot_errors_total`, `_destination_tests_total`.

## What lands in the bucket

Each window (one UTC hour or day of `received_at`) is exported once it has closed. Files per application and stream, Hive-style partitions, then a manifest written last:

```
<prefix>/meteorcloud/v1/app_events/org=<org>/app=<app>/stream=<stream>/dt=2026-12-21/hour=06/part-<export>-20261221T06-000.parquet
<prefix>/meteorcloud/v1/_manifests/export=<export>/dt=2026-12-21/hour=06/manifest.json
```

Columns: `event_id`, `organization_id`, `application_id`, `application`, `device_id` (null for cloud applications), `environment`, `stream`, `type`, `ts`, `received_at`, `seq`, `schema_version`, `data` (the payload as a JSON string), then one `data_<name>` per typed column.

### Typed columns and personal data

An export can pull payload fields into their own typed columns, so analysts don't parse JSON, and keep personal data out of the bucket:

```json
{"columns": [{"name": "temp", "path": "temp", "type": "float64"},
             {"name": "email", "path": "user.email", "type": "string", "hash": true}],
 "include_data": false}
```

- `path` is keys separated by dots (up to 8 levels); `type` is `string`, `int64`, `float64`, `bool` or `timestamp` (an ISO 8601 string). A missing field or a value of another type is written as null, never an error. Up to 50 columns.
- `hash: true` writes `hex(SHA-256(salt + value))` instead of the value. The salt is fixed per export (never shown), so the same value hashes the same in every file and rows can still be joined or counted per user, but the value can't be looked up in public tables.
- `include_data: false` leaves out the raw `data` column. It is off by default when a column is hashed, and an export with hashed columns and `include_data: true` is refused: the raw payload would still contain the value. Turn it off too when an unlisted field is personal data.
- Upgrade the export-worker together with, or before, the control plane: an older worker ignores `columns` and `include_data` and writes the whole payload.
- Columns can change on a running export; the next window uses them. Read files of both shapes with `union_by_name = true` (DuckDB) or schema merging (Spark). Each manifest lists its `columns` and `fields`. Files are zstd-compressed. File names are fixed per window, so a retried window overwrites the same files and is never duplicated; read a window only once its manifest exists.

Limits worth knowing:

- Rows that reach ClickHouse more than `EXPORT_CLOSE_DELAY` after their window ended are not exported (the window is already written). Raise the delay if ingestion can lag that much.
- A window older than the app retention period (`DATAPLANE_RETENTION_APP_DAYS`) when it is written, for example a backfill or an export that failed for weeks, is still written, but its manifest has `"complete": false`: some rows may have been deleted first.
- If rows arrive in a window while it is written, the worker writes it again later (same file names).
- Retention waits for exports: app events a running export has not written are kept up to `DATAPLANE_EXPORT_DELETE_GRACE_DAYS` (7) past `DATAPLANE_RETENTION_APP_DAYS`, for every organization (retention is per installation). Alerts `DataExportBehind` and `DataExportIncomplete` ([runbooks](../observability.md#dataexportbehind)).
- A pause, delete or edit (bucket, keys, applications, streams) takes effect after the window in progress. While the worker cannot reach the control plane it starts no new window.
- The schedule cannot change once files are written (the partition layout differs); create a new export instead.

A quick look (it reads every file, also those of windows still being written; a loader reads the files each manifest lists):

```sql
-- DuckDB
SELECT stream, avg(CAST(json_extract(data, '$.temp') AS DOUBLE))
FROM read_parquet('s3://acme-iot/meteorcloud/meteorcloud/v1/app_events/**/*.parquet', hive_partitioning = true)
GROUP BY stream;
```

End-to-end check against MinIO and ClickHouse: `python3 scripts/export-e2e.py --worker <path to export-worker>` (see the script's header for the containers it expects).
