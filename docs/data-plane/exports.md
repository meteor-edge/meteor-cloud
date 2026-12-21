# Data exports

An organization can export what its applications send (app SDK data) to **Parquet files in its own S3-compatible bucket**, hourly or daily. Analysts load or query the files in any warehouse or query engine, and data scientists train models on them. Exports are off until an owner or admin turns one on.

Status: the control-plane API is in place. The `export-worker` that writes the files, the retention check and the console page follow (issue #271).

## Set up an export (API)

Owners and admins (`export.manage`) manage exports; every member with `export.read` (all system roles) sees them. `EXPORT_WORKER_URL` must point at the export-worker and `EXPORT_WORKER_TOKEN` must be set to the same random value on both, otherwise `GET /api/v1/organizations/{org}/exports/capabilities` answers `{"available": false}` and saving a destination answers 503. `available` only means both are set, not that the worker answers: when testing or saving a bucket, a worker that rejects the token answers 502 (`export_worker_error`) and one that cannot be reached answers 503 (`export_worker_unreachable`).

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

States: `draft` (saved, not running), `active`, `paused`, `failing` (the last window failed; `last_error` says why, and the worker keeps retrying). `exported_until`, `rows_total`, `bytes_total` and `files_total` show progress. Every change is in the audit log.
