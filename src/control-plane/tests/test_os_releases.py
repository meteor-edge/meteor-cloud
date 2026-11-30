"""A/B OS releases (kind os_image): catalog rules, strict deploy targeting, reports.

docs/fleet/os-updates.md.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.devices.capabilities import normalize_capabilities
from app.devices.models import Device
from app.releases.kinds import ReleaseKind, validate_release_spec, version_tuple
from tests.conftest import auth_header, create_org_with_owner, create_user

MENDER = b"MENDER artifact (simulated tar)"
UNIT = b"[Unit]\nDescription=x\n[Service]\nExecStart=/bin/true\n"


def _setup(client: TestClient, db_session: Session):
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    headers = auth_header(client, "owner@example.com")
    token = client.post(
        f"/api/v1/organizations/{org.id}/registration-tokens", headers=headers, json={"name": "Bootstrap"}
    ).json()["token"]
    return org, headers, token


def _upload(client: TestClient, org_id, headers, *, kind: str = "os_update", name: str = "meteor-os"):
    response = client.post(
        f"/api/v1/organizations/{org_id}/artifacts",
        headers=headers,
        data={"name": name, "version": "2.0", "type": kind},
        files={"file": ("meteor-os-2.mender", MENDER, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _os_release(client: TestClient, org_id, headers, artifact_id, **spec):
    return client.post(
        f"/api/v1/organizations/{org_id}/releases",
        headers=headers,
        json={
            "name": "meteor-os",
            "version": "2.0",
            "kind": "os_image",
            "artifact_id": artifact_id,
            "spec": {"engine": "mender", "artifact_name": "meteor-os-2", **spec},
        },
    )


def _device(client: TestClient, db_session: Session, token: str, name: str, mac: str, caps: dict | None, agent="0.6.0"):
    reg = client.post("/api/v1/agent/register", json={"token": token, "mac_addresses": [mac], "name": name}).json()
    device = db_session.get(Device, uuid.UUID(reg["device_id"]))
    assert device is not None
    if caps is not None:
        device.metadata_ = {"capabilities": caps}
    device.agent_version = agent
    db_session.commit()
    return reg["device_id"]


def _ab(engine: str = "mender", device_type: str = "raspberrypi4_64", **extra) -> dict:
    return {
        "systemd": True,
        "docker": True,
        "deploy_kinds": ["systemd", "docker", "docker_compose", "os_image"],
        "os": {"engine": engine, "device_type": device_type, "booted": "meteor-os-1", **extra},
    }


def test_mender_release_needs_an_os_update_artifact(client: TestClient, db_session: Session) -> None:
    org, headers, _ = _setup(client, db_session)
    artifact = _upload(client, org.id, headers)
    created = _os_release(client, org.id, headers, artifact["id"], compatible_device_types=["raspberrypi4_64"])
    assert created.status_code == 201, created.text
    spec = created.json()["spec"]
    assert spec == {
        "engine": "mender",
        "artifact_name": "meteor-os-2",
        "compatible_device_types": ["raspberrypi4_64"],
        "commit_timeout_seconds": 600,
    }

    wrong = _upload(client, org.id, headers, kind="systemd", name="unit")
    refused = _os_release(client, org.id, headers, wrong["id"])
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "artifact_type_mismatch"

    missing = _os_release(client, org.id, headers, None)
    assert missing.json()["error"]["code"] == "artifact_required"

    with_image = _os_release(client, org.id, headers, artifact["id"], image="x/os:1")
    assert with_image.status_code == 422


def test_kairos_release_needs_a_registry_image_and_no_artifact(client: TestClient, db_session: Session) -> None:
    org, headers, _ = _setup(client, db_session)
    artifact = _upload(client, org.id, headers)
    with_file = _os_release(client, org.id, headers, artifact["id"], engine="kairos")
    assert with_file.status_code == 422
    no_registry = _os_release(client, org.id, headers, None, engine="kairos", image="quay.io/kairos/os:1")
    assert no_registry.status_code == 422
    assert "registry" in no_registry.json()["error"]["message"]


@pytest.mark.parametrize(
    "spec",
    [
        {"artifact_name": "-bad"},
        {"artifact_name": "ok", "engine": "rauc"},
        {"artifact_name": "ok", "commit_timeout_seconds": 10},
        {"artifact_name": "ok", "min_agent_version": "latest"},
        {"artifact_name": "ok", "compatible_device_types": ["bad board"]},
        {"artifact_name": "ok", "unknown": 1},
    ],
)
def test_os_spec_refusals(spec: dict) -> None:
    with pytest.raises(ValidationAppError):
        validate_release_spec(ReleaseKind.OS_IMAGE, spec)


def test_os_workload_key_is_reserved() -> None:
    with pytest.raises(ValidationAppError, match="reserved"):
        validate_release_spec(ReleaseKind.DOCKER, {"container_name": "os", "image": "nginx"})
    assert validate_release_spec(ReleaseKind.DOCKER, {"container_name": "osx", "image": "nginx"})


def test_version_tuple() -> None:
    assert version_tuple("0.6.1") == (0, 6, 1)
    assert version_tuple("v1.2.3-dev") == (1, 2, 3)
    assert version_tuple(None) is None
    assert version_tuple("dev") is None


def test_deploy_targets_only_matching_ab_devices(client: TestClient, db_session: Session) -> None:
    org, headers, token = _setup(client, db_session)
    artifact = _upload(client, org.id, headers)
    release = _os_release(
        client, org.id, headers, artifact["id"], compatible_device_types=["raspberrypi4_64"], min_agent_version="0.6.0"
    ).json()
    devices = {
        "ok": _device(client, db_session, token, "pi4-ab", "aa:bb:cc:00:00:01", _ab()),
        "stock": _device(
            client, db_session, token, "pi4-stock", "aa:bb:cc:00:00:02", {"systemd": True, "deploy_kinds": ["systemd"]}
        ),
        "silent": _device(client, db_session, token, "never-said", "aa:bb:cc:00:00:03", None),
        "kairos": _device(client, db_session, token, "pi4-kairos", "aa:bb:cc:00:00:04", _ab(engine="kairos")),
        "board": _device(client, db_session, token, "pi5", "aa:bb:cc:00:00:05", _ab(device_type="raspberrypi5")),
        "old": _device(client, db_session, token, "old-agent", "aa:bb:cc:00:00:06", _ab(), agent="0.5.9"),
        "busy": _device(client, db_session, token, "busy", "aa:bb:cc:00:00:07", _ab(phase="verifying")),
    }
    created = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"release_id": release["id"], "target": {"device_ids": list(devices.values())}},
    )
    assert created.status_code == 201, created.text
    rows = {row["device_id"]: row for row in created.json()["devices"]}
    assert rows[devices["ok"]]["status"] == "pending"
    expected = {
        "stock": "A/B OS image",
        "silent": "A/B OS image",
        "kairos": "kairos OS engine",
        "board": "raspberrypi5",
        "old": "too old",
        "busy": "another OS update",
    }
    for key, why in expected.items():
        assert rows[devices[key]]["status"] == "skipped", key
        assert why in rows[devices[key]]["last_error"], (key, rows[devices[key]]["last_error"])

    # The device's desired software has the OS under workload "os".
    software = client.get(f"/api/v1/organizations/{org.id}/devices/{devices['ok']}/software", headers=headers).json()
    items = software["items"] if isinstance(software, dict) else software
    assert [item["workload_key"] for item in items] == ["os"]


def test_deploy_refuses_when_no_device_matches(client: TestClient, db_session: Session) -> None:
    org, headers, token = _setup(client, db_session)
    artifact = _upload(client, org.id, headers)
    release = _os_release(client, org.id, headers, artifact["id"]).json()
    stock = _device(client, db_session, token, "stock", "aa:bb:cc:00:01:01", {"systemd": True})
    response = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"release_id": release["id"], "target": {"device_ids": [stock]}},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "os_image_mismatch"


def test_os_release_cannot_have_a_public_url(client: TestClient, db_session: Session) -> None:
    org, headers, token = _setup(client, db_session)
    artifact = _upload(client, org.id, headers)
    release = _os_release(client, org.id, headers, artifact["id"]).json()
    device = _device(client, db_session, token, "pi", "aa:bb:cc:00:02:01", _ab())
    response = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={
            "release_id": release["id"],
            "target": {"device_ids": [device]},
            "endpoint": {"port": 80},
        },
    )
    assert response.status_code == 422


def test_capabilities_os_is_cleaned() -> None:
    caps = normalize_capabilities(
        {
            "os": {
                "engine": "mender",
                "booted": "meteor-os-1",
                "pending": True,
                "data_free_bytes": 1024,
                "explicit_commit": "yes",
                "root_mode": 7,
                "future_feature": True,
            }
        }
    )
    # Known keys with a wrong type go; keys a newer agent sends are kept.
    assert caps["os"] == {
        "engine": "mender",
        "booted": "meteor-os-1",
        "pending": True,
        "data_free_bytes": 1024,
        "future_feature": True,
    }
    assert "os" not in normalize_capabilities({"os": {"engine": ""}})
    assert "os" not in normalize_capabilities({"os": "mender"})


def test_capabilities_os_updates() -> None:
    # A stock image says false; an A/B report always means true; a wrong type goes.
    assert normalize_capabilities({"os_updates": False})["os_updates"] is False
    assert normalize_capabilities({"os_updates": False, "os": {"engine": "mender"}})["os_updates"] is True
    assert "os_updates" not in normalize_capabilities({"os_updates": "yes"})
    assert "os_updates" not in normalize_capabilities({})


def test_heartbeat_reports_the_os_phase(client: TestClient, db_session: Session) -> None:
    org, headers, token = _setup(client, db_session)
    artifact = _upload(client, org.id, headers)
    release = _os_release(client, org.id, headers, artifact["id"]).json()
    reg = client.post(
        "/api/v1/agent/register", json={"token": token, "mac_addresses": ["aa:bb:cc:00:03:01"], "name": "pi"}
    ).json()
    device_headers = {"Authorization": f"Bearer {reg['device_token']}"}

    def beat(*reports: dict) -> dict:
        response = client.post(
            "/api/v1/agent/heartbeat",
            headers=device_headers,
            json={"agent_version": "0.6.0", "capabilities": _ab(), "software_report": list(reports)},
        )
        assert response.status_code == 200, response.text
        return response.json()

    beat()  # the capabilities arrive first
    created = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"release_id": release["id"], "target": {"device_ids": [reg["device_id"]]}},
    )
    assert created.status_code == 201, created.text
    desired = beat()["desired_software"]
    assert desired[0]["workload_key"] == "os" and desired[0]["kind"] == "os_image"
    assert desired[0]["artifact_id"] == artifact["id"]

    def software() -> dict:
        listed = client.get(f"/api/v1/organizations/{org.id}/devices/{reg['device_id']}/software", headers=headers)
        return listed.json()[0]

    beat({"workload_key": "os", "sync_status": "updating", "progress_percent": 75, "phase": "rebooting"})
    assert software()["phase"] == "rebooting"
    # A progress-only report keeps the phase.
    beat({"workload_key": "os", "sync_status": "updating", "progress_percent": 80})
    assert software()["phase"] == "rebooting"
    beat(
        {
            "workload_key": "os",
            "sync_status": "in_sync",
            "health": "healthy",
            "installed_release_id": release["id"],
            "installed_version": "2.0",
            "progress_percent": 100,
        }
    )
    row = software()
    assert row["phase"] is None and row["sync_status"] == "in_sync"

    bad = client.post(
        "/api/v1/agent/heartbeat",
        headers=device_headers,
        json={"software_report": [{"workload_key": "os", "phase": "flashing"}]},
    )
    # A malformed report is dropped, never fails the heartbeat (that would take the device offline).
    assert bad.status_code == 200
    assert software()["phase"] is None


def _named_os_release(client: TestClient, org_id, headers, version: str, artifact_name: str) -> dict:
    artifact = _upload(client, org_id, headers, name=f"meteor-os-{version}")
    created = client.post(
        f"/api/v1/organizations/{org_id}/releases",
        headers=headers,
        json={
            "name": "meteor-os",
            "version": version,
            "kind": "os_image",
            "artifact_id": artifact["id"],
            "spec": {"engine": "mender", "artifact_name": artifact_name},
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _os_device(client: TestClient, db_session: Session, token: str, name: str, mac: str) -> dict:
    reg = client.post("/api/v1/agent/register", json={"token": token, "mac_addresses": [mac], "name": name}).json()
    device = db_session.get(Device, uuid.UUID(reg["device_id"]))
    assert device is not None
    device.metadata_ = {"capabilities": _ab()}  # runs meteor-os-1, as flashed
    device.agent_version = "0.6.0"
    db_session.commit()
    return reg


def _report_os(client: TestClient, reg: dict, release: dict, booted: str) -> None:
    response = client.post(
        "/api/v1/agent/heartbeat",
        headers={"Authorization": f"Bearer {reg['device_token']}"},
        json={
            "capabilities": _ab(booted=booted),
            "software_report": [
                {
                    "workload_key": "os",
                    "installed_release_id": release["id"],
                    "installed_version": release["version"],
                    "health": "healthy",
                    "sync_status": "in_sync",
                    "progress_percent": 100,
                }
            ],
        },
    )
    assert response.status_code == 200, response.text


def test_rollback_of_a_first_os_deploy_returns_to_the_flashed_os(client: TestClient, db_session: Session) -> None:
    org, headers, token = _setup(client, db_session)
    flashed = _named_os_release(client, org.id, headers, "1.0", "meteor-os-1")
    newer = _named_os_release(client, org.id, headers, "2.0", "meteor-os-2")
    reg = _os_device(client, db_session, token, "ab-rollback", "aa:bb:cc:dd:70:01")
    deploy = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"release_id": newer["id"], "target": {"device_ids": [reg["device_id"]]}},
    )
    assert deploy.status_code == 201, deploy.text
    _report_os(client, reg, newer, booted="meteor-os-2")

    rolled = client.post(f"/api/v1/organizations/{org.id}/deployments/{deploy.json()['id']}/rollback", headers=headers)
    assert rolled.status_code == 201, rolled.text
    body = rolled.json()
    assert [(item["release_id"], item["target"]["device_ids"]) for item in body["deployments"]] == [
        (flashed["id"], [reg["device_id"]])
    ]
    software = client.get(f"/api/v1/organizations/{org.id}/devices/{reg['device_id']}/software", headers=headers).json()
    assert {row["workload_key"]: row["desired_release_id"] for row in software}["os"] == flashed["id"]


def test_rollback_of_a_first_os_deploy_without_a_release_of_the_flashed_os(
    client: TestClient, db_session: Session
) -> None:
    org, headers, token = _setup(client, db_session)
    newer = _named_os_release(client, org.id, headers, "2.0", "meteor-os-2")
    reg = _os_device(client, db_session, token, "ab-no-base", "aa:bb:cc:dd:70:02")
    deploy = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"release_id": newer["id"], "target": {"device_ids": [reg["device_id"]]}},
    ).json()
    _report_os(client, reg, newer, booted="meteor-os-2")
    rolled = client.post(f"/api/v1/organizations/{org.id}/deployments/{deploy['id']}/rollback", headers=headers)
    assert rolled.status_code == 422, rolled.text
    error = rolled.json()["error"]
    assert error["code"] == "no_previous_release"
    assert "flashed" in error["message"] and ".mender" in error["message"]
