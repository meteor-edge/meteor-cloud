"""systemd services are no longer a kind of app: no new ones, the ones from before can still be removed."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.deploy_helpers import current_deployment, deploy, make_artifact
from tests.test_deployments import _register_device, _setup_release

UNIT_SPEC = {"unit_name": "camera-agent.service"}


def _report(client: TestClient, device: dict) -> None:
    """The device says it runs what it should, and that it can uninstall."""
    response = client.post(
        "/api/v1/agent/heartbeat",
        headers={"Authorization": f"Bearer {device['device_token']}"},
        json={
            "capabilities": {"systemd": True, "actions": ["workload_uninstall"]},
            "software_report": [
                {
                    "workload_key": UNIT_SPEC["unit_name"],
                    "installed_deployment_id": current_deployment(client, device["device_token"]),
                    "health": "healthy",
                    "sync_status": "in_sync",
                }
            ],
        },
    )
    assert response.status_code == 200, response.text


@pytest.fixture()
def before(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch):
    """A device that got two versions of a systemd service from an earlier MeteorCloud."""
    org, headers, token, _ = _setup_release(client, db_session)
    device = _register_device(client, token, name="edge-01", mac="aa:bb:cc:dd:60:01")
    with monkeypatch.context() as earlier:
        earlier.setattr("app.artifacts.service.refuse_removed_kind", lambda kind: None)
        earlier.setattr("app.deployments.service.refuse_removed_kind", lambda kind: None)
        versions = []
        for version in ("1.0", "2.0"):
            artifact = make_artifact(
                client, org.id, headers, name="camera", version=version, kind="systemd", spec=UNIT_SPEC
            )
            versions.append((artifact, deploy(client, org.id, headers, artifact, [device["device_id"]])))
            _report(client, device)
    return org, headers, device, versions


def test_new_ones_are_refused(client: TestClient, before) -> None:
    org, headers, device, ((first, _), _) = before
    base = f"/api/v1/organizations/{org.id}"
    responses = [
        client.post(
            f"{base}/artifacts",
            headers=headers,
            data={"name": "other", "version": "1.0", "kind": "systemd"},
            files={"file": ("other.service", b"[Service]\nExecStart=/bin/true\n", "text/plain")},
        ),
        client.post(f"{base}/artifacts/{first['id']}/versions", headers=headers, json={"version": "3.0"}),
        client.post(
            f"{base}/deployments",
            headers=headers,
            json={"artifact_id": first["id"], "target": {"device_ids": [device["device_id"]]}},
        ),
        client.post(
            f"{base}/deployments/preview",
            headers=headers,
            json={"artifact_id": first["id"], "target": {"device_ids": [device["device_id"]]}},
        ),
    ]
    for response in responses:
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "artifact_kind_removed"


def test_one_from_before_is_listed_rolled_back_and_uninstalled(client: TestClient, before) -> None:
    org, headers, device, ((first, _), (_, latest)) = before
    base = f"/api/v1/organizations/{org.id}"
    listed = client.get(f"{base}/artifacts", headers=headers, params={"name": "camera"}).json()["items"]
    assert {item["version"] for item in listed} == {"1.0", "2.0"}

    rolled = client.post(f"{base}/deployments/{latest['id']}/rollback", headers=headers)
    assert rolled.status_code == 201, rolled.text
    [restored] = rolled.json()["deployments"]
    assert restored["artifact_id"] == first["id"]
    _report(client, device)

    removed = client.post(f"{base}/deployments/{restored['id']}/uninstall", headers=headers, json={})
    assert removed.status_code == 202, removed.text
    assert [item["device_name"] for item in removed.json()["devices"]] == ["edge-01"]
