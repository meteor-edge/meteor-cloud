"""Probes for the services of an installation (System health page)."""

from __future__ import annotations

import os
import socket
import urllib.error
import urllib.request
from pathlib import Path

import psycopg
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.ports.service_health import Probe, ServiceNotReadyError

TIMEOUT_SECONDS = 3.0
# Services take up to 3 s to ask their own dependencies before they answer "not ready".
HTTP_TIMEOUT_SECONDS = 4.0


def _http(url: str) -> Probe:
    def probe() -> None:
        try:
            with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_SECONDS):
                pass
        except urllib.error.HTTPError as exc:
            body = exc.read(2000).decode("utf-8", "replace")
            raise ServiceNotReadyError(f"HTTP {exc.code}: {body}") from exc

    return probe


def _tcp(host: str, port: int) -> Probe:
    def probe() -> None:
        with socket.create_connection((host, port), timeout=TIMEOUT_SECONDS):
            pass

    return probe


def _postgres(settings: Settings) -> Probe:
    def probe() -> None:
        # Its own connection: the API's pool being busy is not the database being down.
        url = make_url(settings.database_url).set(drivername="postgresql")
        dsn = url.render_as_string(hide_password=False)
        with psycopg.connect(dsn, connect_timeout=int(TIMEOUT_SECONDS), autocommit=True) as connection:
            connection.execute("SELECT 1")

    return probe


def _redis(settings: Settings) -> Probe:
    def probe() -> None:
        import redis

        client = redis.Redis.from_url(
            settings.redis_url, socket_timeout=TIMEOUT_SECONDS, socket_connect_timeout=TIMEOUT_SECONDS
        )
        try:
            client.ping()
        finally:
            client.close()

    return probe


def _storage(settings: Settings) -> Probe:
    if settings.object_storage_provider == "filesystem":

        def probe_directory() -> None:
            # Created on first upload, so the nearest existing parent decides.
            path = Path(settings.object_storage_path).resolve()
            while not path.exists():
                path = path.parent
            if not path.is_dir() or not os.access(path, os.W_OK | os.X_OK):
                raise ServiceNotReadyError(f"{path} is not a writable directory")

        return probe_directory

    def probe_bucket() -> None:
        from app.adapters.s3_storage import check_bucket

        problem = check_bucket(settings, timeout=TIMEOUT_SECONDS)
        if problem:
            raise ServiceNotReadyError(problem)

    return probe_bucket


def service_probes(settings: Settings) -> dict[str, Probe]:
    """Probe per service key. A service that is not part of this installation has none."""
    probes: dict[str, Probe] = {"postgres": _postgres(settings), "storage": _storage(settings)}
    if settings.cache_provider == "redis":
        probes["redis"] = _redis(settings)
    if settings.registry_provider != "none":
        probes["registry"] = _http(settings.registry_internal_url.rstrip("/") + "/")
    if settings.mqtt_enabled:
        probes["mqtt-broker"] = _tcp(settings.mqtt_broker_host, settings.mqtt_broker_port)
        probes["mqtt-forwarder"] = _http(settings.data_plane_url.rstrip("/") + "/readyz")
    urls: dict[str, tuple[str, str]] = {
        "data-api": (settings.data_plane_api_url, "/readyz"),
        "export-worker": (settings.export_worker_url, "/status"),
        "clickhouse": (settings.health_clickhouse_url, "/ping"),
        "nats": (settings.health_nats_url, "/healthz?js-enabled-only=true"),
        "device-ingest": (settings.health_device_ingest_url, "/readyz"),
        "clickhouse-writer": (settings.health_clickhouse_writer_url, "/readyz"),
        "rule-processor": (settings.health_rule_processor_url, "/readyz"),
    }
    for key, (base, path) in urls.items():
        if base:
            probes[key] = _http(base.rstrip("/") + path)
    return probes
