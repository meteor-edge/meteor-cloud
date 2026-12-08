"""Tests for desired vs installed device software (Phase 2)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.deploy_helpers import current_deployment, deploy, make_artifact

UNIT = b"[Unit]\nDescription=Camera\n[Service]\nExecStart=/bin/true\n"


def _setup(client: TestClient, db_session: Session):
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    headers = auth_header(client, "owner@example.com")
    token = client.post(
        f"/api/v1/organizations/{org.id}/registration-tokens",
        headers=headers,
        json={"name": "Bootstrap"},
    ).json()["token"]
    registration = client.post(
        "/api/v1/agent/register",
        json={"token": token, "mac_addresses": ["aa:bb:cc:dd:ee:01"], "name": "edge-01"},
    ).json()
    release = make_artifact(
        client, org.id, headers, name="camera-agent", version="1.2.0", spec={"unit_name": "camera-agent.service"}
    )
    return org, headers, registration, release


def test_set_desired_lists_pending_until_agent_reports(client: TestClient, db_session: Session) -> None:
    org, headers, registration, release = _setup(client, db_session)
    device_id = registration["device_id"]

    deploy(client, org.id, headers, release, [device_id])

    listed = client.get(
        f"/api/v1/organizations/{org.id}/devices/{device_id}/software",
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    items = listed.json()
    assert len(items) == 1
    assert items[0]["workload_key"] == "camera-agent.service"
    assert items[0]["desired"]["version"] == "1.2.0"
    assert items[0]["installed_deployment_id"] is None
    assert items[0]["sync_status"] == "pending"

    device_headers = {"Authorization": f"Bearer {registration['device_token']}"}
    desired = client.get("/api/v1/agent/software", headers=device_headers)
    assert desired.status_code == 200
    assert len(desired.json()) == 1
    assert desired.json()[0]["artifact_version"] == "1.2.0"
    assert desired.json()[0]["artifact_id"] == release["id"]
    assert desired.json()[0]["artifact_sha256"] == release["checksum_sha256"]


def test_heartbeat_report_marks_in_sync(client: TestClient, db_session: Session) -> None:
    org, headers, registration, release = _setup(client, db_session)
    device_id = registration["device_id"]
    deploy(client, org.id, headers, release, [device_id])

    device_headers = {"Authorization": f"Bearer {registration['device_token']}"}
    heartbeat = client.post(
        "/api/v1/agent/heartbeat",
        headers=device_headers,
        json={
            "capabilities": {"systemd": True},
            "software_report": [
                {
                    "workload_key": "camera-agent.service",
                    "installed_deployment_id": current_deployment(client, registration["device_token"]),
                    "installed_version": "1.2.0",
                    "health": "healthy",
                }
            ],
        },
    )
    assert heartbeat.status_code == 200, heartbeat.text
    body = heartbeat.json()
    assert body["status"] == "online"
    assert len(body["desired_software"]) == 1

    listed = client.get(
        f"/api/v1/organizations/{org.id}/devices/{device_id}/software",
        headers=headers,
    ).json()
    assert listed[0]["sync_status"] == "in_sync"
    assert listed[0]["health"] == "healthy"
    assert listed[0]["installed"]["version"] == "1.2.0"
    assert listed[0]["progress_percent"] == 100


def test_unknown_workload_report_ignored(client: TestClient, db_session: Session) -> None:
    org, headers, registration, release = _setup(client, db_session)
    device_id = registration["device_id"]
    deploy(client, org.id, headers, release, [device_id])

    device_headers = {"Authorization": f"Bearer {registration['device_token']}"}
    client.post(
        "/api/v1/agent/heartbeat",
        headers=device_headers,
        json={
            "software_report": [
                {
                    "workload_key": "unknown.service",
                    "installed_deployment_id": current_deployment(client, registration["device_token"]),
                    "health": "healthy",
                }
            ],
        },
    )

    listed = client.get(
        f"/api/v1/organizations/{org.id}/devices/{device_id}/software",
        headers=headers,
    ).json()
    assert len(listed) == 1
    assert listed[0]["sync_status"] == "pending"
    assert listed[0]["installed_deployment_id"] is None


def test_empty_software_list_for_new_device(client: TestClient, db_session: Session) -> None:
    org, headers, registration, _release = _setup(client, db_session)
    listed = client.get(
        f"/api/v1/organizations/{org.id}/devices/{registration['device_id']}/software",
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json() == []


def test_an_image_is_pulled_not_downloaded(client: TestClient, db_session: Session) -> None:
    org, headers, registration, _release = _setup(client, db_session)
    image = make_artifact(
        client,
        org.id,
        headers,
        name="web",
        kind="docker",
        spec={
            "container_name": "web",
            "image": "nginx:1.27",
            "image_digest": "sha256:" + "d" * 64,
            "ports": ["8080:80"],
        },
    )
    deploy(client, org.id, headers, image, [registration["device_id"]], overrides={"env": {"MODE": "edge"}})

    item = client.get(
        "/api/v1/agent/software", headers={"Authorization": f"Bearer {registration['device_token']}"}
    ).json()[0]
    assert item["artifact_id"] is None and item["artifact_sha256"] is None
    assert (item["artifact_name"], item["artifact_version"]) == ("web", "1.0.0")
    assert item["spec"]["image"] == "nginx:1.27" and item["spec"]["image_digest"] == "sha256:" + "d" * 64
    assert item["spec"]["container_name"] == "web" and item["spec"]["env"] == {"MODE": "edge"}


def test_lists_a_newer_version_of_the_deployed_artifact(client: TestClient, db_session: Session) -> None:
    import uuid
    from datetime import timedelta

    from app.artifacts.models import Artifact
    from app.devices.models import DeviceType

    org, headers, registration, release = _setup(client, db_session)
    device_id = registration["device_id"]
    deploy(client, org.id, headers, release, [device_id])
    url = f"/api/v1/organizations/{org.id}/devices/{device_id}/software"
    assert client.get(url, headers=headers).json()[0]["newer"] is None

    def upload(version: str) -> Artifact:
        made = make_artifact(
            client, org.id, headers, name="camera-agent", version=version, spec={"unit_name": "camera-agent.service"}
        )
        row = db_session.get(Artifact, uuid.UUID(made["id"]))
        assert row is not None
        # Uploads in one test share a transaction time: order them like real uploads.
        first = db_session.get(Artifact, uuid.UUID(release["id"]))
        assert first is not None
        row.created_at = first.created_at + timedelta(minutes=int(version[2]))
        db_session.flush()
        return row

    upload("1.3.0")
    # The newest upload is for another board: this device is offered the newest it can run.
    other_board = upload("1.4.0")
    board = DeviceType(organization_id=org.id, name="Other board", slug="other-board")
    db_session.add(board)
    db_session.flush()
    other_board.device_types = [board]
    db_session.flush()

    newer = client.get(url, headers=headers).json()[0]["newer"]
    assert newer["version"] == "1.3.0"
