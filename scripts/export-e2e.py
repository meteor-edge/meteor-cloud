#!/usr/bin/env python3
"""End-to-end check of data exports: export-worker + ClickHouse + an S3 bucket (MinIO).

It starts the export-worker binary against a stand-in control plane (this script),
stores application events in ClickHouse, lets the worker export the closed hours,
then downloads the Parquet files and reads them back with DuckDB.

Needs: a built export-worker, ClickHouse and MinIO reachable, `pip install duckdb boto3`.

    docker run -d --name ch -p 8123:8123 -e CLICKHOUSE_PASSWORD=pw clickhouse/clickhouse-server:25.8-alpine
    docker run -d --name minio -p 9000:9000 -e MINIO_ROOT_USER=minioadmin -e MINIO_ROOT_PASSWORD=minioadmin123 \\
        -e MINIO_DEFAULT_BUCKETS=lake bitnamilegacy/minio:2024.12.18-debian-12-r1
    (cd src/data-plane/go && go build -o /tmp/export-worker ./cmd/export-worker)
    python scripts/export-e2e.py --worker /tmp/export-worker
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "e2e-export-worker-token"
DB = "meteorcloud_export_e2e"


class ControlPlane(BaseHTTPRequestHandler):
    snapshot: dict = {"version": "0", "exports": []}
    progress: list[dict] = []
    failures: list[dict] = []

    def log_message(self, *args) -> None:  # quiet
        pass

    def _auth(self) -> bool:
        if self.headers.get("X-Export-Worker-Token") != TOKEN:
            self.send_response(401)
            self.end_headers()
            return False
        return True

    def do_GET(self) -> None:
        if not self._auth():
            return
        body = json.dumps(ControlPlane.snapshot).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if not self._auth():
            return
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        (ControlPlane.progress if self.path.endswith("/progress") else ControlPlane.failures).append(
            {"path": self.path, **data}
        )
        self.send_response(204)
        self.end_headers()


def clickhouse(url: str, password: str, sql: str, body: bytes | None = None) -> str:
    query = urllib.parse.urlencode({"query": sql}) if body is not None else ""
    req = urllib.request.Request(
        f"{url}/?{query}", data=body if body is not None else sql.encode(), method="POST",
        headers={"X-ClickHouse-User": "default", "X-ClickHouse-Key": password},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode()


def worker_post(addr: str, path: str, body: dict, token: str = TOKEN) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://{addr}{path}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "X-Export-Worker-Token": token},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def check(cond: bool, what: str) -> None:
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        sys.exit(1)


def main() -> None:
    import urllib.parse  # noqa: F401  (used by clickhouse())

    p = argparse.ArgumentParser()
    p.add_argument("--worker", default="/tmp/export-worker")
    p.add_argument("--clickhouse", default="http://localhost:8123")
    p.add_argument("--clickhouse-password", default="pw")
    p.add_argument("--s3", default="http://localhost:9000")
    p.add_argument("--bucket", default="lake")
    p.add_argument("--access-key", default="minioadmin")
    p.add_argument("--secret-key", default="minioadmin123")
    args = p.parse_args()

    import boto3
    import duckdb

    server = ThreadingHTTPServer(("127.0.0.1", 0), ControlPlane)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cp_url = f"http://127.0.0.1:{server.server_address[1]}"
    worker_addr = "127.0.0.1:18096"

    clickhouse(args.clickhouse, args.clickhouse_password, f"DROP DATABASE IF EXISTS {DB}")
    env = {
        **os.environ,
        "EXPORT_WORKER_ADDR": worker_addr, "EXPORT_WORKER_TOKEN": TOKEN, "CONTROL_PLANE_URL": cp_url,
        "CLICKHOUSE_URL": args.clickhouse, "CLICKHOUSE_DB": DB, "CLICKHOUSE_USER": "default",
        "CLICKHOUSE_PASSWORD": args.clickhouse_password, "EXPORT_POLL_INTERVAL": "1s", "EXPORT_CLOSE_DELAY": "0s",
        "EXPORT_ROWS_PER_FILE": "40", "EXPORT_ALLOW_PRIVATE_ENDPOINTS": "true", "LOG_FORMAT": "text",
    }
    log = tempfile.NamedTemporaryFile(prefix="export-worker-", suffix=".log", delete=False)
    proc = subprocess.Popen([args.worker], env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://{worker_addr}/readyz", timeout=2) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            check(False, "worker ready (log: %s)" % log.name)
        # Ready means serving; the ClickHouse schema can come a moment later.
        for _ in range(60):
            try:
                clickhouse(args.clickhouse, args.clickhouse_password, f"SELECT 1 FROM {DB}.events LIMIT 0")
                break
            except Exception:
                time.sleep(0.5)
        else:
            check(False, "ClickHouse schema created (log: %s)" % log.name)
        check(True, "worker started and created the ClickHouse schema")

        destination = {
            "endpoint_url": args.s3, "region": "us-east-1", "bucket": args.bucket, "prefix": f"e2e-{uuid.uuid4().hex[:6]}",
            "path_style": True, "access_key_id": args.access_key, "secret_access_key": args.secret_key,
        }
        status, res = worker_post(worker_addr, "/internal/exports/test-destination", {"destination": destination})
        check(status == 200 and res["ok"] is True, "destination test passes for the right keys")
        bad = {**destination, "secret_access_key": "wrong"}
        status, res = worker_post(worker_addr, "/internal/exports/test-destination", {"destination": bad})
        check(res.get("ok") is False and "SignatureDoesNotMatch" in (res.get("error") or ""), f"wrong key refused: {res}")
        status, _ = worker_post(worker_addr, "/internal/exports/test-destination", {"destination": destination}, token="x")
        check(status == 401, "test endpoint refuses a wrong token")

        org, other_org, app_a, app_b = (str(uuid.uuid4()) for _ in range(4))
        hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        start = hour - timedelta(hours=3)
        rows = []
        # 50 readings in the first closed hour (two files of 40 + 10), 7 in the second, 1 cloud job, noise.
        for i in range(50):
            rows.append((org, app_a, "collector", "dev-1", "sensors.temp", start + timedelta(minutes=1, seconds=i),
                         {"temp": 20 + i / 10, "user": "alice@example.com"}))
        for i in range(7):
            rows.append((org, app_a, "collector", "dev-2", "sensors.temp", start + timedelta(hours=1, minutes=i),
                         {"temp": 30}))
        rows.append((org, app_b, "jobs", "", "jobs.done", start + timedelta(minutes=5), {"ok": True}))
        rows.append((org, app_a, "collector", "dev-1", "logs.debug", start + timedelta(minutes=6), {"msg": "skip"}))
        rows.append((org, app_a, "collector", "dev-1", "meteor.lifecycle", start + timedelta(minutes=7), {}))
        rows.append((other_org, app_a, "collector", "dev-9", "sensors.temp", start + timedelta(minutes=8), {"temp": 99}))
        lines = []
        for o, app_id, app, dev, stream, at, data in rows:
            ts = at.strftime("%Y-%m-%d %H:%M:%S.%f")
            lines.append(json.dumps({
                "organization_id": o, "event_id": str(uuid.uuid4()), "stream": stream, "kind": "telemetry",
                "type": stream, "application_id": app_id, "application": app, "device_id": dev,
                "environment": "production", "ts": ts, "received_at": ts, "seq": None, "schema_version": 1,
                "data": json.dumps(data),
            }))
        dup = json.loads(lines[0])
        lines.append(json.dumps(dup))  # the same event stored twice is exported once
        clickhouse(args.clickhouse, args.clickhouse_password,
                   f"INSERT INTO {DB}.events (organization_id, event_id, stream, kind, type, application_id, application, "
                   "device_id, environment, ts, received_at, seq, schema_version, data) FORMAT JSONEachRow",
                   "\n".join(lines).encode())
        check(True, f"stored {len(lines)} events")

        export_id = str(uuid.uuid4())
        ControlPlane.snapshot = {"version": "1", "exports": [{
            "id": export_id, "organization_id": org, "destination_id": str(uuid.uuid4()), "application_ids": [],
            "streams": ["sensors.**", "jobs.*"], "schedule": "hourly", "state": "active",
            "start_at": start.isoformat(), "exported_until": None, "destination": destination,
            "columns": [{"name": "temp", "path": "temp", "type": "float64", "hash": False},
                        {"name": "user", "path": "user", "type": "string", "hash": True}],
            "include_data": True, "hash_salt": "e2e-salt",
        }]}
        deadline = time.time() + 60
        while time.time() < deadline and len(ControlPlane.progress) < 3:
            time.sleep(0.5)
        check(len(ControlPlane.progress) == 3, f"three closed hours reported: {ControlPlane.progress}")
        check(not ControlPlane.failures, f"no failures: {ControlPlane.failures}")
        p0 = ControlPlane.progress[0]
        check(p0["rows"] == 51 and p0["files"] == 3, f"first hour: 51 rows in 3 files ({p0})")
        check(ControlPlane.progress[1]["rows"] == 7 and ControlPlane.progress[2]["rows"] == 0, "second and third hour")

        s3 = boto3.client("s3", endpoint_url=args.s3, aws_access_key_id=args.access_key,
                          aws_secret_access_key=args.secret_key, region_name="us-east-1")
        keys = sorted(o["Key"] for o in s3.list_objects_v2(Bucket=args.bucket, Prefix=destination["prefix"])["Contents"])
        data_keys = [k for k in keys if k.endswith(".parquet")]
        manifests = [k for k in keys if k.endswith("manifest.json")]
        check(len(data_keys) == 4 and len(manifests) == 3, f"4 data files and 3 manifests:\n  " + "\n  ".join(keys))
        check(all(f"/org={org}/" in k and "/dt=" in k and "/hour=" in k for k in data_keys), "Hive-style partitions")
        check(not any("_meteorcloud_check" in k for k in keys), "the connection check left nothing behind")
        manifest = json.loads(s3.get_object(Bucket=args.bucket, Key=manifests[0])["Body"].read())
        check(manifest["rows"] == 51 and len(manifest["files"]) == 3, "manifest lists the hour's files")

        with tempfile.TemporaryDirectory() as tmp:
            for k in data_keys:
                path = os.path.join(tmp, k)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                s3.download_file(args.bucket, k, path)
            con = duckdb.connect()
            glob = os.path.join(tmp, "**", "*.parquet")
            total = con.execute(f"SELECT count(*) FROM read_parquet('{glob}', hive_partitioning = true)").fetchone()[0]
            check(total == 58, f"DuckDB reads 58 rows (50 + 7 + 1), got {total}")
            schema = {r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{glob}')").fetchall()}
            check(schema.get("ts", "").startswith("TIMESTAMP") and schema.get("data") == "VARCHAR"
                  and schema.get("seq") == "BIGINT", f"column types {schema}")
            avg = con.execute(
                f"SELECT round(avg(CAST(json_extract(data, '$.temp') AS DOUBLE)), 2) FROM read_parquet('{glob}', "
                "hive_partitioning = true) WHERE stream = 'sensors.temp'"
            ).fetchone()[0]
            check(avg is not None and 20 < avg < 30, f"payload JSON is queryable (avg temp {avg})")
            nulls = con.execute(
                f"SELECT count(*) FROM read_parquet('{glob}') WHERE stream = 'jobs.done' AND device_id IS NULL"
            ).fetchone()[0]
            check(nulls == 1, "cloud application rows have device_id NULL")
            typed = con.execute(
                f"SELECT round(avg(data_temp), 2), count(DISTINCT data_user), any_value(data_user) "
                f"FROM read_parquet('{glob}', union_by_name = true) WHERE stream = 'sensors.temp' AND data_user IS NOT NULL"
            ).fetchone()
            want_hash = hashlib.sha256(b"e2e-salt" + b"alice@example.com").hexdigest()
            check(schema.get("data_temp") == "DOUBLE" and abs(typed[0] - 22.45) < 0.01 and typed[1] == 1 and typed[2] == want_hash,
                  f"typed column and salted hash ({schema.get('data_temp')}, {typed})")
            leaked = con.execute(
                f"SELECT count(*) FROM read_parquet('{glob}') WHERE organization_id != '{org}' "
                "OR stream LIKE 'meteor.%' OR stream = 'logs.debug'"
            ).fetchone()[0]
            check(leaked == 0, "no other organization, platform stream or unselected stream")

        # The same data as gzipped CSV, to its own prefix.
        csv_destination = {**destination, "prefix": destination["prefix"] + "-csv"}
        ControlPlane.progress.clear()
        csv_id = str(uuid.uuid4())
        ControlPlane.snapshot = {"version": "2", "exports": [{
            **ControlPlane.snapshot["exports"][0], "id": csv_id, "format": "csv",
            "destination": csv_destination,
        }]}

        def csv_reports() -> list[dict]:
            return [p for p in ControlPlane.progress if csv_id in p["path"]]

        deadline = time.time() + 60
        while time.time() < deadline and len(csv_reports()) < 3:
            time.sleep(0.5)
        # At least 3: a fourth (empty) hour closes when the clock passes the hour.
        check(len(csv_reports()) >= 3 and not ControlPlane.failures, f"CSV export: {ControlPlane.progress}")
        keys = sorted(o["Key"] for o in s3.list_objects_v2(Bucket=args.bucket, Prefix=csv_destination["prefix"] + "/")["Contents"])
        csv_keys = [k for k in keys if k.endswith(".csv.gz")]
        check(len(csv_keys) == 4 and not any(k.endswith(".parquet") for k in keys), "4 gzipped CSV files, no Parquet")
        manifest = json.loads(s3.get_object(Bucket=args.bucket, Key=[k for k in keys if k.endswith("manifest.json")][0])["Body"].read())
        check(manifest["file_format"] == "csv" and manifest["files"][0]["key"].endswith(".csv.gz"), "manifest says csv")
        with tempfile.TemporaryDirectory() as tmp:
            for k in csv_keys:
                path = os.path.join(tmp, k)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                s3.download_file(args.bucket, k, path)
            con = duckdb.connect()
            glob = os.path.join(tmp, "**", "*.csv.gz")
            rows = con.execute(f"SELECT count(*) FROM read_csv('{glob}', hive_partitioning = true)").fetchone()[0]
            check(rows == 58, f"DuckDB reads 58 CSV rows, got {rows}")
            cloud = con.execute(
                f"SELECT count(*) FROM read_csv('{glob}') WHERE stream = 'jobs.done' AND device_id IS NULL"
            ).fetchone()[0]
            check(cloud == 1, "CSV: cloud application rows have an empty device_id")
            avg = con.execute(
                f"SELECT round(avg(CAST(json_extract(data, '$.temp') AS DOUBLE)), 2) FROM read_csv('{glob}') "
                "WHERE stream = 'sensors.temp'"
            ).fetchone()[0]
            check(avg is not None and 20 < avg < 30, f"CSV: payload JSON is queryable (avg temp {avg})")
        print("all checks passed")
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        server.shutdown()


if __name__ == "__main__":
    main()
