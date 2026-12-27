"""App data charts: authorized here, discovered and served by the data plane (ClickHouse)."""

from __future__ import annotations

import io
import json
import urllib.error
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.adapters.data_plane_api import DataPlaneHttpApi
from app.applications.dependencies import get_data_plane_api
from app.core.exceptions import AppError
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user


class _FakeDataPlane:
    def __init__(self, streams: list[dict] | None = None) -> None:
        self.calls: list[dict] = []
        self.streams = streams or []

    def get_device_app_streams(self, *, organization_id, device_id, params):
        self.calls.append({"kind": "streams", "organization_id": organization_id, "device_id": device_id, **params})
        return {"streams": self.streams, "more_streams": 2}

    def get_device_app_metrics(self, *, organization_id, device_id, params):
        self.calls.append({"kind": "metrics", "organization_id": organization_id, "device_id": device_id, **params})
        return {
            "start": params["start"],
            "end": params["end"],
            "bucket_seconds": 900,
            "series": [
                {"name": f, "points": [{"t": params["start"], "avg": 87.0, "min": 80.0, "max": 90.0, "count": 4}]}
                for f in params["fields"].split(",")
            ],
        }

    def open_device_app_metrics_csv(self, *, organization_id, device_id, params):
        self.calls.append({"kind": "csv", "organization_id": organization_id, "device_id": device_id, **params})
        return iter([b'"time","soc_percent"\n', b'"2026-12-21 06:00:00.000000",87\n'])


def _device(client: TestClient, db_session: Session):
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    headers = auth_header(client, "owner@example.com")
    token = client.post(
        f"/api/v1/organizations/{org.id}/registration-tokens",
        headers=headers,
        json={"name": "Bootstrap", "max_uses": 5},
    ).json()["token"]
    device = client.post("/api/v1/agent/register", json={"token": token, "mac_addresses": ["aa:bb:cc:dd:ee:51"]}).json()
    return org, headers, device["device_id"]


def test_app_streams_are_authorized_and_named(client: TestClient, db_session: Session) -> None:
    org, headers, device_id = _device(client, db_session)
    app = client.post(
        f"/api/v1/organizations/{org.id}/applications",
        headers=headers,
        json={"slug": "energy", "name": "Energy monitor"},
    )
    assert app.status_code == 201, app.text
    app_id = app.json()["id"]
    removed = str(uuid.uuid4())
    fake = _FakeDataPlane(
        [
            {
                "application_id": app_id,
                "application": "energy",
                "stream": "energy.metrics",
                "fields": ["soc_percent", "phases.l1"],
                "latest": [
                    {"value": 87.5, "at": "2026-12-18T12:00:00Z"},
                    {"value": 230, "at": "2026-12-18T11:59:00Z"},
                ],
                "more_fields": 3,
                "last_seen": "2026-12-18T12:00:00Z",
            },
            {
                "application_id": removed,
                "application": "old",
                "stream": "energy.metrics",
                "fields": ["soc_percent"],
                "more_fields": 0,
                "last_seen": "2026-12-18T11:00:00Z",
            },
            {"application_id": "not-a-uuid", "stream": "x", "fields": []},
        ]
    )
    client.app.dependency_overrides[get_data_plane_api] = lambda: fake
    url = f"/api/v1/organizations/{org.id}/devices/{device_id}/app-streams"

    response = client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["range"] == "7d" and body["more_streams"] == 2
    assert [(s["application_name"], s["stream"]) for s in body["streams"]] == [
        ("Energy monitor", "energy.metrics"),
        ("Removed app", "energy.metrics"),
    ]
    assert body["streams"][0]["fields"] == ["soc_percent", "phases.l1"] and body["streams"][0]["more_fields"] == 3
    assert body["streams"][0]["metrics"] == [
        {"name": "soc_percent", "label": "Soc", "unit": "%", "value": 87.5, "at": "2026-12-18T12:00:00Z"},
        {"name": "phases.l1", "label": "Phases l1", "unit": "", "value": 230.0, "at": "2026-12-18T11:59:00Z"},
    ]
    assert body["streams"][1]["metrics"][0]["value"] is None  # an older data plane does not tell
    call = fake.calls[0]
    assert call["organization_id"] == org.id and str(call["device_id"]) == device_id
    assert call["since"].endswith("Z")
    assert client.get(url + "?range=1h", headers=headers).status_code == 200

    # Viewer may read; a stranger and a missing device are refused before the data plane is asked.
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    assert client.get(url, headers=auth_header(client, "viewer@example.com")).status_code == 200
    create_user(db_session, email="stranger@example.com")
    calls = len(fake.calls)
    assert client.get(url, headers=auth_header(client, "stranger@example.com")).status_code in (403, 404)
    missing = f"/api/v1/organizations/{org.id}/devices/{uuid.uuid4()}/app-streams"
    assert client.get(missing, headers=headers).status_code == 404
    assert len(fake.calls) == calls


def test_app_telemetry_series(client: TestClient, db_session: Session) -> None:
    org, headers, device_id = _device(client, db_session)
    fake = _FakeDataPlane()
    client.app.dependency_overrides[get_data_plane_api] = lambda: fake
    app_id = str(uuid.uuid4())
    url = f"/api/v1/organizations/{org.id}/devices/{device_id}/app-telemetry"
    query = f"?application_id={app_id}&stream=energy.metrics&fields=soc_percent,phases.l1,soc_percent"

    response = client.get(url + query, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stream"] == "energy.metrics" and body["application_id"] == app_id and body["range"] == "24h"
    assert [s["name"] for s in body["series"]] == ["soc_percent", "phases.l1"]
    call = fake.calls[-1]
    assert call["bucket"] == "15m" and call["fields"] == "soc_percent,phases.l1" and call["application_id"] == app_id
    assert client.get(url + query + "&range=30d", headers=headers).status_code == 200
    assert fake.calls[-1]["bucket"] == "6h"

    calls = len(fake.calls)
    for bad in (
        f"?application_id={app_id}&stream=meteor.device.metrics&fields=cpu_percent",
        f"?application_id={app_id}&stream=Energy&fields=a",
        f"?application_id={app_id}&stream=meteor%0A&fields=a",
        f"?application_id={app_id}&stream=energy.metrics&fields=a%0A",
        f"?application_id={app_id}&stream=energy.metrics&fields=a.b.c",
        f"?application_id={app_id}&stream=energy.metrics&fields=" + ",".join(f"f{i}" for i in range(17)),
        f"?application_id={app_id}&stream=energy.metrics&fields=,",
        "?application_id=nope&stream=energy.metrics&fields=a",
        f"?application_id={app_id}&stream=energy.metrics",
    ):
        assert client.get(url + bad, headers=headers).status_code == 422, bad
    assert len(fake.calls) == calls, "invalid requests must not reach the data plane"


def test_app_telemetry_without_data_plane_is_503(client: TestClient, db_session: Session) -> None:
    org, headers, device_id = _device(client, db_session)
    client.app.dependency_overrides[get_data_plane_api] = lambda: None
    response = client.get(f"/api/v1/organizations/{org.id}/devices/{device_id}/app-streams", headers=headers)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "telemetry_unavailable"


def test_adapter_passes_not_supported_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """A data plane on PostgreSQL answers 501; the console must see why, not a generic 502."""
    body = json.dumps({"error": {"code": "not_supported", "message": "App charts need the ClickHouse event store."}})

    def fake_urlopen(request, timeout):
        assert "/app-streams?since=" in request.full_url
        raise urllib.error.HTTPError(request.full_url, 501, "Not Implemented", {}, io.BytesIO(body.encode()))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    api = DataPlaneHttpApi(SimpleNamespace(data_plane_api_url="http://data-plane:8092", data_plane_internal_token="t"))
    with pytest.raises(AppError) as err:
        api.get_device_app_streams(organization_id=uuid.uuid4(), device_id=uuid.uuid4(), params={"since": "x"})
    assert err.value.status_code == 501 and "ClickHouse" in str(err.value)

    # Other calls keep mapping a 501 to a data plane error.
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout: (_ for _ in ()).throw(
            urllib.error.HTTPError(request.full_url, 501, "Not Implemented", {}, io.BytesIO(b"{}"))
        ),
    )
    with pytest.raises(AppError) as err:
        api.list_events(organization_id=uuid.uuid4(), params={})
    assert err.value.status_code == 502


def test_app_telemetry_csv_download(client: TestClient, db_session: Session) -> None:
    org, headers, device_id = _device(client, db_session)
    fake = _FakeDataPlane()
    client.app.dependency_overrides[get_data_plane_api] = lambda: fake
    app_id = str(uuid.uuid4())
    url = f"/api/v1/organizations/{org.id}/devices/{device_id}/app-telemetry.csv"
    query = f"?application_id={app_id}&stream=energy.metrics&fields=soc_percent,phases.l1&range=7d"

    response = client.get(url + query, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="energy.metrics-') and disposition.endswith('-7d.csv"')
    assert response.text == '"time","soc_percent"\n"2026-12-21 06:00:00.000000",87\n'
    call = fake.calls[-1]
    assert call["kind"] == "csv" and call["fields"] == "soc_percent,phases.l1" and call["application_id"] == app_id
    assert "bucket" not in call and call["start"].endswith("Z") and call["end"].endswith("Z")

    # Same checks as the chart: viewers may download, strangers and bad streams never reach the data plane.
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    assert client.get(url + query, headers=auth_header(client, "viewer@example.com")).status_code == 200
    create_user(db_session, email="stranger@example.com")
    calls = len(fake.calls)
    assert client.get(url + query, headers=auth_header(client, "stranger@example.com")).status_code in (403, 404)
    bad = f"?application_id={app_id}&stream=meteor.device.metrics&fields=cpu_percent"
    assert client.get(url + bad, headers=headers).status_code == 422
    assert client.get(url + query.replace("7d", "90d"), headers=headers).status_code == 422
    assert len(fake.calls) == calls


def test_app_telemetry_csv_download_for_chosen_dates(client: TestClient, db_session: Session) -> None:
    org, headers, device_id = _device(client, db_session)
    fake = _FakeDataPlane()
    client.app.dependency_overrides[get_data_plane_api] = lambda: fake
    url = f"/api/v1/organizations/{org.id}/devices/{device_id}/app-telemetry.csv"
    base = {"application_id": str(uuid.uuid4()), "stream": "energy.metrics", "fields": "soc_percent"}

    def get(**window: str):
        return client.get(url, params={**base, **window}, headers=headers)

    # Any UTC offset is accepted; the data plane and the file name get UTC.
    response = get(start="2026-12-01T01:00:00+01:00", end="2026-12-03T12:30:00Z")
    assert response.status_code == 200, response.text
    call = fake.calls[-1]
    assert (call["start"], call["end"]) == ("2026-12-01T00:00:00Z", "2026-12-03T12:30:00Z")
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="energy.metrics-20261201T0000Z-20261203T1230Z.csv"'
    )
    assert get(start="2026-12-01T00:00:00Z", end="2027-01-01T00:00:00Z").status_code == 200  # 31 days

    calls = len(fake.calls)
    for bad in (
        {"start": "2026-12-01T00:00:00Z"},
        {"end": "2026-12-01T00:00:00Z"},
        {"start": "2026-12-02T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
        {"start": "2026-12-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
        {"start": "2026-12-01T00:00:00Z", "end": "2027-01-01T00:01:00Z"},
        {"start": "2026-12-01T00:00:00", "end": "2026-12-02T00:00:00"},  # no UTC offset
        {"start": "yesterday", "end": "2026-12-02T00:00:00Z"},
    ):
        assert get(**bad).status_code == 422, bad
    assert len(fake.calls) == calls, "invalid windows must not reach the data plane"


def test_adapter_csv_download_streams_and_maps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    api = DataPlaneHttpApi(SimpleNamespace(data_plane_api_url="http://data-plane:8092", data_plane_internal_token="t"))
    seen = {}

    def ok(request, timeout):
        seen["url"], seen["token"] = request.full_url, request.get_header("X-data-plane-internal-token")
        return io.BytesIO(b"time,a\n1,2\n")

    monkeypatch.setattr("urllib.request.urlopen", ok)
    body = api.open_device_app_metrics_csv(organization_id=uuid.uuid4(), device_id=uuid.uuid4(), params={"fields": "a"})
    assert b"".join(body) == b"time,a\n1,2\n"
    assert "/app-metrics.csv?fields=a" in seen["url"] and seen["token"] == "t"

    # Too many rows: the data plane's 413 and its message reach the console before any byte is sent.
    too_many = json.dumps({"error": {"code": "too_many_rows", "message": "pick a shorter range"}}).encode()
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout: (_ for _ in ()).throw(
            urllib.error.HTTPError(request.full_url, 413, "Too Large", {}, io.BytesIO(too_many))
        ),
    )
    with pytest.raises(AppError) as err:
        api.open_device_app_metrics_csv(organization_id=uuid.uuid4(), device_id=uuid.uuid4(), params={})
    assert err.value.status_code == 413 and "shorter range" in str(err.value)


def test_adapter_csv_download_fails_cleanly_before_the_first_byte(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(io.BytesIO):
        def read(self, *_):
            raise ConnectionResetError("reset")

    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: Broken())
    api = DataPlaneHttpApi(SimpleNamespace(data_plane_api_url="http://data-plane:8092", data_plane_internal_token="t"))
    with pytest.raises(AppError) as err:
        api.open_device_app_metrics_csv(organization_id=uuid.uuid4(), device_id=uuid.uuid4(), params={})
    assert err.value.status_code == 503
