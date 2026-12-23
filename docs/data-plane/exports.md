# Data exports

An organization can export what its applications send (app SDK data) to **Parquet or CSV files in its own S3-compatible bucket**, hourly or daily. Analysts load or query the files in any warehouse or query engine, and data scientists train models on them. On a Compose install with ClickHouse the export worker is already running: an owner or admin adds a bucket and the first hourly export starts.

Built in issue #271: API and console, the `export-worker`, typed and hashed columns, retention that waits for exports, re-export. [Load the files](#load-the-files) has recipes for analysts and data scientists.

## Set up an export (console)

**Settings → Data export** (owners and admins; other members see the exports read-only). Add a bucket: Amazon S3 needs region, bucket, and keys that may only write that bucket and prefix; another S3-compatible store also needs its HTTPS endpoint. **Save bucket** tests the connection, stores the secret encrypted, and starts an hourly Parquet export of every application stream. **Custom export** is only for CSV, a daily schedule, or a subset of streams. Each export shows its state, how far it got, rows, files and size, and the bucket's error when it fails. **Pause**, **Switch on**, **Delete** and **Re-export** from a time are on the same row. Times in the form are in your browser's time zone; windows are cut in UTC.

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

   `"format": "csv"` writes gzipped CSV instead of Parquet (default `"parquet"`); see [CSV files](#csv-files).

3. **Control it:** `POST .../exports/{id}/activate` (draft or paused to active), `POST .../exports/{id}/pause`, `PATCH .../exports/{id}`, `DELETE .../exports/{id}`. Files already in the bucket stay there. A destination in use cannot be deleted.

4. **Re-export** (after fixing data, or to fill a bucket that lost files): `POST .../exports/{id}/reexport` with `{"from": "2026-12-01T00:00:00Z"}` moves `exported_until` back; the worker writes every window from then on again, replacing those files (same names). `from` must be after `start_at` and before `exported_until`. Windows older than app retention are written with what is left (`"complete": false`). If a stream had more files in a window before, the extra old part files stay; the window's manifest lists the current ones.

States: `draft` (saved, not running), `active`, `paused`, `failing` (the last window failed; `last_error` says why, and the worker keeps retrying). `exported_until`, `rows_total`, `bytes_total` and `files_total` show progress. Every change is in the audit log.

## Run the export-worker (operators)

The `export-worker` binary is in the data-api image. It needs ClickHouse (it reads app data there) and a token shared only with the control plane.

- **Compose (laptop):** `deploy/compose/.env.example` already starts the `export` profile with ClickHouse. Local MinIO needs `EXPORT_ALLOW_PRIVATE_ENDPOINTS=true`.
- **Ansible / `make up` / `make aws-up`:** when the data API and ClickHouse run, the installer starts `export-worker`, generates `EXPORT_WORKER_TOKEN`, and sets `EXPORT_WORKER_URL`. Port 8096 stays on the Compose network. Private bucket endpoints stay refused (`EXPORT_ALLOW_PRIVATE_ENDPOINTS=false`).
- **Helm:** `exports.enabled: true` with `clickhouse.enabled` or `clickhouse.external.url`. The chart generates the token and sets `EXPORT_WORKER_URL`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `EXPORT_CLOSE_DELAY` | `15m` | A window is exported this long after it ends, so late events land in it |
| `EXPORT_CONCURRENCY` | `2` | Exports worked on at the same time |
| `EXPORT_MAX_WINDOWS_PER_PASS` | `24` | Windows per export per pass (backfills catch up over several passes) |
| `EXPORT_ROWS_PER_FILE` | `1000000` | Rows per data file (Parquet or CSV) |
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

Columns: `event_id`, `organization_id`, `application_id`, `application`, `device_id` (null for cloud applications), `environment`, `stream`, `type`, `ts`, `received_at`, `seq`, `schema_version`, `data` (the payload as a JSON string), then one `data_<name>` per typed column. Files are zstd-compressed, timestamps are UTC with microseconds. File names are fixed per export and window, so a retried window overwrites its own files. Old part files can stay behind when a window is written again with fewer files or after an edit of applications or streams, and two exports to the same prefix share folders: the window's manifest is the list of its current files.

### CSV files

With `"format": "csv"` each data file is `part-…-000.csv.gz` (gzip, content type `application/gzip`) in the same folders, with the same columns in the same order and a header row. Strings are quoted; a null is an empty field, so an empty string is `""`. Timestamps look like `2026-12-21 06:00:00.000000` (UTC), and `data` is the payload as a JSON string. CSV has no column types: tell your loader the types (the manifest's `columns` and `fields`), or use Parquet. Manifests say `"file_format": "csv"`.

The format can only change while the export is a draft (code `export_format_locked`): readers pick files by folder or extension, so formats never mix in one export. Create another export, ideally with its own bucket prefix, for the other format. An export-worker older than this feature ignores `format` and writes Parquet; upgrade it first.

Values are written as sent: a string from a device that starts with `=`, `+`, `-` or `@` can run as a formula when the file is opened in a spreadsheet. Open untrusted exports in a spreadsheet only through its import dialog with text columns.

Quick read in DuckDB: `SELECT * FROM read_csv('s3://acme-iot/meteorcloud/meteorcloud/v1/app_events/**/*.csv.gz', hive_partitioning = true)`. pandas: `pd.read_csv("part-….csv.gz")` (gzip is detected from the name).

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
- Columns can change on a running export; the next window uses them. Read files of both shapes with `union_by_name = true` (DuckDB) or schema merging (Spark). Each manifest lists its `columns` and `fields`.

Limits worth knowing:

- Rows that reach ClickHouse more than `EXPORT_CLOSE_DELAY` after their window ended are not exported (the window is already written). Raise the delay if ingestion can lag that much.
- A window older than the app retention period (`DATAPLANE_RETENTION_APP_DAYS`) when it is written, for example a backfill or an export that failed for weeks, is still written, but its manifest has `"complete": false`: some rows may have been deleted first.
- If rows arrive in a window while it is written, the worker writes it again later (same file names).
- Retention waits for exports: app events a running export has not written are kept up to `DATAPLANE_EXPORT_DELETE_GRACE_DAYS` (7) past `DATAPLANE_RETENTION_APP_DAYS`, for every organization (retention is per installation). Alerts `DataExportBehind` and `DataExportIncomplete` ([runbooks](../observability.md#dataexportbehind)).
- A pause, delete or edit (bucket, keys, applications, streams) takes effect after the window in progress. While the worker cannot reach the control plane it starts no new window.
- The schedule cannot change once files are written (the partition layout differs); create a new export with its own bucket prefix instead, so hourly and daily folders never mix.

## Load the files

Rules for any loader:

- **Load per manifest.** A window is complete once `_manifests/export=<id>/dt=…[/hour=…]/manifest.json` exists. Its `files` list is the window's current data: load exactly those keys. Listing the data folders also picks up files still uploading, old parts left by a rewrite, and other exports' files.
- **A window can be written again** (a retry, a re-export, rows that arrived late). Its manifest then has a newer `written_at`: replace the window in your table. Rows carry no export id, so store `export_id` from the manifest next to the rows (or load one export per table) and delete by it.
- **Schemas change** when columns or `include_data` change: map columns by name and add new ones to your table.
- `"complete": false` means retention may have deleted rows before they were exported.

**Incremental load from the manifests** (Python, any database; here DuckDB). Safe to run again and again: a window is loaded once, and again only when it was rewritten. Set `EXPORT_ID` to the export to load.

```python
import json
import boto3
import duckdb

BUCKET, PREFIX, EXPORT_ID = "acme-iot", "meteorcloud", "<export id>"
CSV_TYPES = {"ts": "TIMESTAMPTZ", "received_at": "TIMESTAMPTZ", "seq": "BIGINT", "schema_version": "USMALLINT"}
FIELD_TYPES = {"string": "VARCHAR", "int64": "BIGINT", "float64": "DOUBLE", "bool": "BOOLEAN", "timestamp": "TIMESTAMPTZ"}
s3 = boto3.client("s3")  # MinIO: boto3.client("s3", endpoint_url="http://minio.example.com:9000", ...)
db = duckdb.connect("analytics.duckdb")
db.execute("SET TimeZone = 'UTC'")  # CSV timestamps are UTC without a zone suffix
db.execute("CREATE TABLE IF NOT EXISTS loaded_windows (manifest VARCHAR PRIMARY KEY, written_at VARCHAR)")
db.execute("CREATE TABLE IF NOT EXISTS app_events (export_id VARCHAR, event_id VARCHAR, received_at TIMESTAMPTZ)")

pages = s3.get_paginator("list_objects_v2").paginate(
    Bucket=BUCKET, Prefix=f"{PREFIX}/meteorcloud/v1/_manifests/export={EXPORT_ID}/")
for page in pages:
    for obj in page.get("Contents", []):
        m = json.loads(s3.get_object(Bucket=BUCKET, Key=obj["Key"])["Body"].read())
        seen = db.execute("SELECT written_at FROM loaded_windows WHERE manifest = ?", [obj["Key"]]).fetchone()
        if seen and seen[0] == m["written_at"]:
            continue
        db.execute("BEGIN")
        db.execute("DELETE FROM app_events WHERE export_id = ? AND received_at >= ? AND received_at < ?",
                   [m["export_id"], m["window_start"], m["window_end"]])
        if m.get("file_format") == "csv":  # CSV has no types: take them from the manifest
            types = {c: CSV_TYPES.get(c, "VARCHAR") for c in m["columns"]}
            types |= {f"data_{f['name']}": "VARCHAR" if f.get("hash") else FIELD_TYPES[f["type"]]
                      for f in m.get("fields", [])}
            part, source = "part.csv.gz", f"read_csv('part.csv.gz', header = true, types = {types!r})"
        else:
            part, source = "part.parquet", "'part.parquet'"
        for f in m["files"]:
            s3.download_file(BUCKET, f["key"], part)
            have = {r[0] for r in db.execute("DESCRIBE app_events").fetchall()}
            for name, kind, *_ in db.execute(f"DESCRIBE SELECT * FROM {source}").fetchall():
                if name not in have:  # a new typed column: add it
                    db.execute(f'ALTER TABLE app_events ADD COLUMN "{name}" {kind}')
            db.execute(f"INSERT INTO app_events BY NAME SELECT ? AS export_id, * FROM {source}", [m["export_id"]])
        db.execute("INSERT OR REPLACE INTO loaded_windows VALUES (?, ?)", [obj["Key"], m["written_at"]])
        db.execute("COMMIT")
```

### Quick reads (exploration)

The recipes below read the folders directly. Good for a notebook or a one-off query; they can count rows twice when old parts stayed behind or two exports share a prefix, so deduplicate on `event_id` (as shown) or use the loader above for anything that must add up. Examples use bucket `acme-iot` and prefix `meteorcloud`; for MinIO add its endpoint and path-style addressing as in each comment. Partition folders become columns `org`, `app`, `stream`, `dt` and, for hourly exports, `hour`.

**DuckDB**:

```sql
INSTALL httpfs; LOAD httpfs;
CREATE SECRET (TYPE s3, KEY_ID '...', SECRET '...', REGION 'eu-central-1');
-- MinIO: add ENDPOINT 'minio.example.com:9000', URL_STYLE 'path', USE_SSL false
WITH events AS (
  SELECT DISTINCT ON (event_id) *
  FROM read_parquet('s3://acme-iot/meteorcloud/meteorcloud/v1/app_events/**/*.parquet',
                    hive_partitioning = true, union_by_name = true)
  WHERE dt >= DATE '2026-12-01')
SELECT stream, count(*) AS rows, avg(data_temp) AS temp, avg(CAST(data->>'$.humidity' AS DOUBLE)) AS humidity
FROM events GROUP BY stream;
```

**pandas / pyarrow** (training data). Unify the files' schemas, or columns added later are dropped:

```python
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.fs as pafs

s3 = pafs.S3FileSystem(access_key="...", secret_key="...", region="eu-central-1")
# MinIO: pafs.S3FileSystem(..., endpoint_override="minio.example.com:9000", scheme="http")
root = "acme-iot/meteorcloud/meteorcloud/v1/app_events"
first = ds.dataset(root, filesystem=s3, format="parquet", partitioning="hive")
schema = pa.unify_schemas([f.physical_schema for f in first.get_fragments()] + [first.partitioning.schema])
events = ds.dataset(root, filesystem=s3, format="parquet", partitioning="hive", schema=schema)
df = events.to_table(filter=ds.field("stream") == "sensors.temp").to_pandas().drop_duplicates("event_id")
```

**ClickHouse** (your analytics cluster): name the columns, so files of another shape map by name:

```sql
INSERT INTO analytics.app_events (event_id, application, device_id, stream, received_at, data)
SELECT event_id, application, device_id, stream, received_at, data
FROM s3('https://acme-iot.s3.eu-central-1.amazonaws.com/meteorcloud/meteorcloud/v1/app_events/**/*.parquet',
        '<key id>', '<secret>', 'Parquet')
SETTINGS schema_inference_make_columns_nullable = 1;
```

Use a `ReplacingMergeTree` ordered by `event_id` so reruns and rewritten windows collapse.

**Spark** (Databricks, EMR, any Spark 3):

```python
df = (spark.read.option("mergeSchema", "true")
      .parquet("s3a://acme-iot/meteorcloud/meteorcloud/v1/app_events/")
      .dropDuplicates(["event_id"]))
df.where("stream = 'sensors.temp' AND dt >= '2026-12-01'").groupBy("app").count().show()
```

**Trino and other engines with external tables**: point an external Parquet table at `<prefix>/meteorcloud/v1/app_events/`, with every folder level as a partition column in order, then refresh partitions after each load. Hourly export in Trino's Hive connector (for a daily export leave out `hour`; set `hive.timestamp-precision=MICROSECONDS` in the catalog for full precision):

```sql
CREATE TABLE hive.analytics.app_events (
  event_id varchar, organization_id varchar, application_id varchar, application varchar, device_id varchar,
  environment varchar, type varchar, ts timestamp(6), received_at timestamp(6), seq bigint,
  schema_version integer, data varchar,
  org varchar, app varchar, stream varchar, dt varchar, hour varchar)
WITH (external_location = 's3://acme-iot/meteorcloud/meteorcloud/v1/app_events/', format = 'PARQUET',
      partitioned_by = ARRAY['org', 'app', 'stream', 'dt', 'hour']);
CALL hive.system.sync_partition_metadata('analytics', 'app_events', 'ADD');
```

Partition columns go last in the column list. The file's `stream` column is then read from the folder name, which has the same value.
