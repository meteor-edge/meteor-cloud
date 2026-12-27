"""Roll back or uninstall on one device of a Deploy that went to several: the others keep it."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deployments.models import DeploymentDevice
from app.device_actions.service import DeviceActionService
from tests.test_deployment_rollback import _deploy, _systemd_release
from tests.test_deployments import _register_device, _report, _setup_release


@pytest.fixture
def fleet(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch):
    """Two devices that ran v1 and both failed on v2."""
    monkeypatch.setattr("app.deployments.uninstall._agent_can_uninstall", lambda device: True)
    monkeypatch.setattr(DeviceActionService, "_wake", lambda self, device_id: None)
    org, headers, token, v1 = _setup_release(client, db_session)
    a, b = (
        _register_device(client, token, name=f"one-{name}", mac=f"aa:bb:cc:dd:51:0{index}")
        for index, name in enumerate("ab")
    )
    v2 = _systemd_release(client, org.id, headers, "2.0.0")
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


def test_rollback_of_one_device_leaves_the_others(fleet) -> None:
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


def test_uninstall_from_one_device_leaves_the_others(fleet) -> None:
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

    # Neither a retry nor a rollback of the Deploy brings it back on the first device.
    whole = client.get(f"{url}/rollback-preview", headers=headers).json()
    assert [group["device_ids"] for group in whole["groups"]] == [[b]]
    assert [item["device_id"] for item in whole["skipped"]] == [a]
    assert client.post(f"{url}/retry-failed", headers=headers).status_code == 200
    assert _software(client, base, headers, a)["desired"] is None
