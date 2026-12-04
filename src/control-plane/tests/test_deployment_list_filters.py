"""Deploys list: every version of one artifact, one device's Deploys, and what each Deploy replaced."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.deploy_helpers import make_artifact
from tests.test_deployments import _register_device, _setup_release


def test_filters_by_artifact_and_device_and_shows_previous(client: TestClient, db_session: Session) -> None:
    org, headers, token, first = _setup_release(client, db_session)
    second = make_artifact(
        client, org.id, headers, name="camera-agent", version="1.3.0", spec={"unit_name": "camera-agent.service"}
    )
    other = make_artifact(client, org.id, headers, name="thermo", version="0.1.0", spec={"unit_name": "thermo.service"})
    kiosk = _register_device(client, token, name="kiosk", mac="aa:bb:cc:dd:20:01")
    lobby = _register_device(client, token, name="lobby", mac="aa:bb:cc:dd:20:02")
    base = f"/api/v1/organizations/{org.id}/deployments"

    def deploy(artifact: dict, device: dict) -> dict:
        response = client.post(
            base,
            headers=headers,
            json={"artifact_id": artifact["id"], "target": {"device_ids": [device["device_id"]]}},
        )
        assert response.status_code == 201, response.text
        return response.json()

    one = deploy(first, kiosk)
    two = deploy(second, kiosk)
    deploy(other, lobby)

    def listed(**params: str) -> list[dict]:
        response = client.get(base, headers=headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()["items"]

    # Every version of the artifact, whatever the case of the name.
    assert [item["id"] for item in listed(artifact_name="Camera-Agent")] == [two["id"], one["id"]]
    assert [item["artifact"]["name"] for item in listed(device_id=lobby["device_id"])] == ["thermo"]
    assert len(listed(device_id=kiosk["device_id"], artifact_name="thermo")) == 0

    by_id = {item["id"]: item for item in listed()}
    # 1.3.0 replaced 1.2.0 on the kiosk: a rollback of it goes back there.
    assert by_id[two["id"]]["previous"] == [
        {"deployment_id": one["id"], "name": "camera-agent", "version": "1.2.0", "devices": 1}
    ]
    assert by_id[one["id"]]["previous"] == []
