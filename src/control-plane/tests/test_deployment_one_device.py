"""Roll back or uninstall on one device of a Deploy that went to several: the others keep it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deployments.models import Deployment, DeploymentDevice
from app.device_actions.service import DeviceActionService
from app.devices.models import Device
from tests.test_deployment_rollback import _camera_release, _deploy
from tests.test_deployments import _register_device, _report, _setup_release

# Client, base URL, headers, the failed Deploy of v2, both artifacts, both device IDs.
type Fleet = tuple[TestClient, str, dict[str, str], dict[str, Any], dict[str, Any], dict[str, Any], str, str]


@pytest.fixture
def fleet(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    """Two devices that ran v1 and both failed on v2."""
    monkeypatch.setattr("app.deployments.uninstall._agent_can_uninstall", lambda device: True)
    monkeypatch.setattr(DeviceActionService, "_wake", lambda self, device_id: None)
    org, headers, token, v1 = _setup_release(client, db_session)
    a, b = (
        _register_device(client, token, name=f"one-{name}", mac=f"aa:bb:cc:dd:51:0{index}")
        for index, name in enumerate("ab")
    )
    v2 = _camera_release(client, org.id, headers, "2.0.0")
    ids = [a["device_id"], b["device_id"]]
    _deploy(client, org.id, headers, v1, ids)
    for reg in (a, b):
        _report(client, reg, v1, health="healthy")
    bad = _deploy(client, org.id, headers, v2, ids)
    for reg in (a, b):
        _report(client, reg, v2, health="unhealthy", last_error="crash")
    bad_id = uuid.UUID(bad["id"])
    for row in db_session.scalars(select(DeploymentDevice).where(DeploymentDevice.deployment_id == bad_id)):
        row.status = "failed"
    db_session.commit()
    return client, f"/api/v1/organizations/{org.id}", headers, bad, v1, v2, a["device_id"], b["device_id"]


def _software(client: TestClient, base: str, headers: dict, device_id: str) -> dict:
    (row,) = client.get(f"{base}/devices/{device_id}/software", headers=headers).json()
    return row


def test_rollback_of_one_device_leaves_the_others(fleet: Fleet) -> None:
    client, base, headers, bad, v1, v2, a, b = fleet
    url = f"{base}/deployments/{bad['id']}"
    assert _software(client, base, headers, a)["has_previous"] is True
    preview = client.get(f"{url}/rollback-preview?device_id={a}", headers=headers).json()
    assert [group["device_ids"] for group in preview["groups"]] == [[a]]

    rolled = client.post(f"{url}/rollback?device_id={a}", headers=headers)
    assert rolled.status_code == 201, rolled.text
    (created,) = rolled.json()["deployments"]
    assert created["target"]["device_ids"] == [a] and created["name"].endswith("on one-a")
    assert _software(client, base, headers, a)["desired"]["artifact_id"] == v1["id"]
    assert _software(client, base, headers, b)["desired"]["artifact_id"] == v2["id"]

    # The Deploy goes on for the other device; its retry does not write to the first one again.
    assert client.get(url, headers=headers).json()["rolled_back"] is False
    again = client.post(f"{url}/rollback?device_id={a}", headers=headers)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "deployment_replaced")
    assert client.post(f"{url}/retry-failed", headers=headers).status_code == 200
    assert _software(client, base, headers, a)["desired"]["artifact_id"] == v1["id"]
    assert _software(client, base, headers, b)["sync_status"] == "pending"


def test_uninstall_from_one_device_leaves_the_others(fleet: Fleet) -> None:
    client, base, headers, bad, _, v2, a, b = fleet
    url = f"{base}/deployments/{bad['id']}"
    preview = client.get(f"{url}/uninstall-preview?device_id={a}", headers=headers).json()
    assert [item["device_id"] for item in preview["devices"]] == [a]

    done = client.post(f"{url}/uninstall?device_id={a}", headers=headers, json={"device_ids": [a]})
    assert done.status_code == 202, done.text
    assert [item["device_id"] for item in done.json()["devices"]] == [a]
    assert _software(client, base, headers, a)["sync_status"] == "uninstalling"
    assert _software(client, base, headers, b)["desired"]["artifact_id"] == v2["id"]
    assert client.get(url, headers=headers).json()["uninstalled_at"] is None

    states = {row["device_id"]: row["uninstall_state"] for row in client.get(url, headers=headers).json()["devices"]}
    assert states[a] is not None and states[b] is None

    # Neither a retry nor a rollback of the Deploy brings it back on the first device.
    whole = client.get(f"{url}/rollback-preview", headers=headers).json()
    assert [group["device_ids"] for group in whole["groups"]] == [[b]]
    assert [item["device_id"] for item in whole["skipped"]] == [a]
    assert client.post(f"{url}/retry-failed", headers=headers).status_code == 200
    assert _software(client, base, headers, a)["desired"] is None


def test_a_retry_does_not_bring_back_what_was_uninstalled_after_a_rollback(fleet: Fleet, db_session: Session) -> None:
    client, base, headers, bad, _, _, a, _ = fleet
    url = f"{base}/deployments/{bad['id']}"
    (back,) = client.post(f"{url}/rollback?device_id={a}", headers=headers).json()["deployments"]
    db_session.get(Deployment, uuid.UUID(back["id"])).status = "completed"
    db_session.commit()
    removed = client.post(f"{base}/deployments/{back['id']}/uninstall?device_id={a}", headers=headers, json={})
    assert removed.status_code == 202, removed.text
    assert client.post(f"{url}/retry-failed", headers=headers).status_code == 200
    assert _software(client, base, headers, a)["desired"] is None


def test_a_retry_says_when_every_failed_device_got_something_else(fleet: Fleet) -> None:
    client, base, headers, bad, _, _, a, b = fleet
    url = f"{base}/deployments/{bad['id']}"
    for device_id in (a, b):
        assert client.post(f"{url}/rollback?device_id={device_id}", headers=headers).status_code == 201
    retried = client.post(f"{url}/retry-failed", headers=headers)
    assert (retried.status_code, retried.json()["error"]["code"]) == (409, "deployment_replaced")


def test_a_device_that_cannot_install_it_any_more_is_not_rolled_back(fleet: Fleet, db_session: Session) -> None:
    client, base, headers, bad, _, v2, a, _ = fleet
    bad_id = uuid.UUID(bad["id"])
    row = db_session.scalar(
        select(DeploymentDevice).where(
            DeploymentDevice.deployment_id == bad_id, DeploymentDevice.device_id == uuid.UUID(a)
        )
    )
    device = db_session.get(Device, uuid.UUID(a))
    row.status, device.metadata_ = "updating", {"capabilities": {"docker": False}}
    db_session.commit()
    url = f"{base}/deployments/{bad['id']}"
    refused = client.post(f"{url}/rollback?device_id={a}", headers=headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "device_not_supported")
    assert client.get(f"{url}/rollback-preview?device_id={a}", headers=headers).json()["blocked_reason"]
    db_session.refresh(row)
    assert row.status == "updating"
    assert _software(client, base, headers, a)["desired"]["artifact_id"] == v2["id"]


def test_a_rollback_on_one_device_does_not_hold_up_the_next_wave(fleet: Fleet, db_session: Session) -> None:
    client, base, headers, bad, _, _, a, b = fleet
    row = db_session.scalar(
        select(DeploymentDevice).where(
            DeploymentDevice.deployment_id == uuid.UUID(bad["id"]), DeploymentDevice.device_id == uuid.UUID(a)
        )
    )
    row.status = "updating"
    db_session.commit()
    url = f"{base}/deployments/{bad['id']}"
    assert client.post(f"{url}/rollback?device_id={a}", headers=headers).status_code == 201
    detail = client.get(url, headers=headers).json()
    assert {item["device_id"]: item["status"] for item in detail["devices"]} == {a: "cancelled", b: "failed"}
    # It had an earlier version: the page must not call it a failed first install.
    assert detail["has_previous"] is True


def test_apps_for_a_device_are_versions_its_type_can_run(fleet: Fleet) -> None:
    client, base, headers, _, _, v2, a, _ = fleet
    other = client.post(f"{base}/device-types", headers=headers, json={"name": "Other", "slug": "other-type"})
    assert other.status_code == 201, other.text
    v3 = client.post(
        f"{base}/artifacts/{v2['id']}/versions",
        headers=headers,
        json={"version": "3.0.0", "device_type_ids": [other.json()["id"]]},
    )
    assert v3.status_code == 201, v3.text
    packages = f"{base}/artifacts/packages?kind=docker"
    assert client.get(packages, headers=headers).json()["items"][0]["latest"]["version"] == "3.0.0"
    fitting = client.get(f"{packages}&device_id={a}", headers=headers).json()["items"]
    assert [item["latest"]["version"] for item in fitting] == ["2.0.0"]
    assert client.get(f"{packages}&device_id={uuid.uuid4()}", headers=headers).status_code == 404
