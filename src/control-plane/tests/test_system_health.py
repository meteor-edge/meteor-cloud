"""System health page: which services work, and what is said about the ones that do not."""

from __future__ import annotations

import threading
import uuid

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app.adapters.s3_storage import check_bucket
from app.adapters.service_probes import service_probes
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, decode_access_token
from app.identity.models import User
from app.identity.service import AuthenticationService
from app.main import app
from app.ports.service_health import ServiceNotReadyError
from app.system_health.catalog import SERVICES
from app.system_health.router import get_system_health_checker
from app.system_health.service import SystemHealthChecker

URL = "/api/v1/system/services"


def _ok() -> None:
    return None


def _down() -> None:
    raise ConnectionRefusedError("clickhouse.internal:8123 refused")


def _not_ready() -> None:
    raise ServiceNotReadyError("nats: not connected")


def _statuses(probes, profiles=None, **kwargs) -> dict[str, str]:
    return {s.key: s.status for s in SystemHealthChecker(probes, profiles=profiles, **kwargs).check().services}


def test_each_kind_of_status() -> None:
    statuses = _statuses({"postgres": _ok, "clickhouse": _down, "device-ingest": _not_ready})
    assert statuses["control-plane"] == "working"
    assert statuses["postgres"] == "working"
    assert statuses["clickhouse"] == "down"
    assert statuses["device-ingest"] == "problem"
    assert statuses["export-worker"] == "off"  # not configured
    assert "redis" not in statuses  # rate limits are kept in memory instead


def test_a_silent_service_outside_the_compose_profiles_is_off_not_down() -> None:
    probes = {"nats": _down, "clickhouse": _down, "postgres": _down}
    statuses = _statuses(probes, frozenset({"clickhouse", "mosquitto"}))
    assert statuses["nats"] == "off"
    assert statuses["clickhouse"] == "down"
    assert statuses["postgres"] == "down"
    assert _statuses(probes, frozenset())["nats"] == "off"  # Compose without any profile
    assert _statuses(probes, None)["nats"] == "down"  # Kubernetes: the address is only set when it is used


def test_a_service_that_worked_before_is_down_even_outside_the_profiles(monkeypatch) -> None:
    # Started with --profile flags on a running stack, which the control plane does not know.
    monkeypatch.setattr("app.system_health.service.CACHE_SECONDS", 0)
    probes = {"nats": _ok}
    checker = SystemHealthChecker(probes, profiles=frozenset())
    checker.check()
    checker._probes = {"nats": _down}
    assert {s.key: s.status for s in checker.check().services}["nats"] == "down"


def test_artifact_storage_must_be_a_directory(tmp_path) -> None:
    def probe(path):
        settings = Settings(_env_file=None, OBJECT_STORAGE_PROVIDER="filesystem", OBJECT_STORAGE_PATH=str(path))
        return service_probes(settings)["storage"]

    probe(tmp_path / "created" / "later")()
    (tmp_path / "file").write_text("x")
    with pytest.raises(ServiceNotReadyError):
        probe(tmp_path / "file")()


def test_a_hanging_probe_is_not_started_again(monkeypatch) -> None:
    monkeypatch.setattr("app.system_health.service.CACHE_SECONDS", 0)
    release, calls = threading.Event(), []

    def hang() -> None:
        calls.append(1)
        release.wait(30)

    checker = SystemHealthChecker({"storage": hang}, profiles=None, deadline=0.05)
    try:
        checker.check()
        checker.check()
    finally:
        release.set()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("code", "auto_create", "problem"),
    [
        ("NoSuchKey", True, None),
        ("AccessDenied", True, None),
        ("NoSuchBucket", True, None),
        ("NoSuchBucket", False, "NoSuchBucket"),
        ("InvalidAccessKeyId", True, "InvalidAccessKeyId"),
    ],
)
def test_bucket_check(monkeypatch, code, auto_create, problem) -> None:
    class Client:
        def get_object(self, **_):
            raise ClientError({"Error": {"Code": code}}, "GetObject")

        def close(self) -> None: ...

    monkeypatch.setattr("app.adapters.s3_storage.boto3.client", lambda *_a, **_k: Client())
    settings = Settings(_env_file=None, OBJECT_STORAGE_AUTO_CREATE_BUCKET=auto_create)
    assert check_bucket(settings, timeout=1) == problem


def test_a_hanging_service_does_not_hold_up_the_page() -> None:
    release = threading.Event()
    try:
        statuses = _statuses({"storage": lambda: release.wait(30), "postgres": _ok}, deadline=0.2)
    finally:
        release.set()
    assert statuses["storage"] == "down"
    assert statuses["postgres"] == "working"


def test_checks_are_shared_for_a_few_seconds() -> None:
    calls = []
    checker = SystemHealthChecker({"postgres": lambda: calls.append(1)}, profiles=None)
    checker.check()
    checker.check()
    assert len(calls) == 1


def test_every_service_is_explained() -> None:
    for service in SERVICES:
        assert service.name and service.description and service.impact
    assert len({s.key for s in SERVICES}) == len(SERVICES)


def test_probes_follow_the_settings() -> None:
    bare = service_probes(Settings(_env_file=None, CACHE_PROVIDER="memory", MQTT_ENABLED=False))
    assert set(bare) == {"postgres", "storage"}
    full = service_probes(
        Settings(
            _env_file=None,
            CACHE_PROVIDER="redis",
            MQTT_ENABLED=True,
            DATA_PLANE_API_URL="http://data-api:8092",
            EXPORT_WORKER_URL="http://export-worker:8096",
            HEALTH_CLICKHOUSE_URL="http://clickhouse:8123",
            HEALTH_NATS_URL="http://nats:8222",
            HEALTH_DEVICE_INGEST_URL="http://device-ingest:8093",
            HEALTH_CLICKHOUSE_WRITER_URL="http://clickhouse-writer:8095",
            HEALTH_RULE_PROCESSOR_URL="http://rule-processor:8094",
            REGISTRY_PROVIDER="distribution",
            REGISTRY_PUBLIC_HOST="registry.example.com",
            REGISTRY_TOKEN_REALM="https://example.com/api/v1/registry/token",
        )
    )
    assert set(full) == {s.key for s in SERVICES} - {"control-plane"}


@pytest.fixture
def broken_checker():
    checker = SystemHealthChecker({"postgres": _down, "nats": _not_ready}, profiles=None)
    app.dependency_overrides[get_system_health_checker] = lambda: checker
    yield
    app.dependency_overrides.pop(get_system_health_checker, None)


def test_endpoint_needs_a_token(broken_checker) -> None:
    client = TestClient(app)
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers={"Authorization": "Bearer nonsense"}).status_code == 401


def _token(**claims) -> dict[str, str]:
    token = create_access_token(
        subject="7d0a5b52-58f5-4f0b-9f07-1d9a3b7f4a10", settings=get_settings(), extra_claims=claims
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("claims", [{}, {"platform_admin": False}, {"platform_admin": "true"}])
def test_endpoint_is_for_platform_admins_only(broken_checker, claims) -> None:
    response = TestClient(app).get(URL, headers=_token(**claims))
    assert response.status_code == 403
    assert "services" not in response.text


@pytest.mark.parametrize("admin", [True, False])
def test_sign_in_says_who_is_a_platform_admin(admin) -> None:
    user = User(id=uuid.uuid4(), is_superuser=admin, token_version=0)
    issued = AuthenticationService(None, settings=get_settings()).issue_access_token(user)
    assert decode_access_token(issued.access_token)["platform_admin"] is admin


def test_endpoint_answers_without_the_database_and_hides_internals(broken_checker) -> None:
    # No database fixture: the token alone is enough, or the page could not report a dead database.
    response = TestClient(app).get(URL, headers=_token(platform_admin=True))
    assert response.status_code == 200
    services = {s["key"]: s for s in response.json()["services"]}
    assert services["postgres"]["status"] == "down"
    assert services["nats"]["status"] == "problem"
    assert "internal" not in response.text and "not connected" not in response.text
