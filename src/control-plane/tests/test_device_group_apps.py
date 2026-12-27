"""The apps on a device group's devices, and Deploys limited to an artifact's device types."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.deployments.software_models import DeviceSoftware
from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.deploy_helpers import deploy, make_artifact
from tests.test_deployments import _register_device


def _setup(client: TestClient, db_session: Session, devices: int):
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    headers = auth_header(client, "owner@example.com")
    base = f"/api/v1/organizations/{org.id}"
    token = client.post(f"{base}/registration-tokens", headers=headers, json={"name": "Bootstrap"}).json()["token"]
    ids = [
        _register_device(client, token, name=f"edge-{index}", mac=f"aa:bb:cc:dd:61:0{index}")["device_id"]
        for index in range(devices)
    ]
    return org, headers, base, ids


def _image(client: TestClient, org, headers: dict, name: str, version: str = "1.0") -> dict:
    spec = {"image": f"registry.example.com/{name}:{version}", "container_name": name}
    return make_artifact(client, org.id, headers, name=name, version=version, kind="docker", spec=spec)


def test_group_lists_the_apps_on_its_devices(client: TestClient, db_session: Session) -> None:
    org, headers, base, (a, b, outside) = _setup(client, db_session, 3)
    group = client.post(f"{base}/device-groups", headers=headers, json={"name": "Plant A"}).json()
    url = f"{base}/device-groups/{group['id']}/apps"
    for device_id in (a, b):
        client.patch(f"{base}/devices/{device_id}", headers=headers, json={"device_group_id": group["id"]})
    assert client.get(url, headers=headers).json() == []

    v1 = _image(client, org, headers, "camera", "1.0")
    first = client.post(
        f"{base}/deployments",
        headers=headers,
        json={"artifact_id": v1["id"], "target": {"group_ids": [group["id"]]}},
    ).json()
    # Installed on one device of the group only, and on a device outside it.
    sensor = deploy(client, org.id, headers, _image(client, org, headers, "sensor"), [b, outside])
    second = deploy(client, org.id, headers, _image(client, org, headers, "camera", "2.0"), [a])
    row = db_session.query(DeviceSoftware).filter_by(device_id=uuid.UUID(b), workload_key="sensor").one()
    row.sync_status = "failed"
    db_session.commit()

    camera, other = client.get(url, headers=headers).json()
    assert (camera["workload_key"], camera["version"], camera["deployment_id"]) == ("camera", "2.0", second["id"])
    assert (camera["devices"], camera["other_deploys"], camera["pending"], camera["problems"]) == (2, 1, 2, 0)
    assert first["id"] != camera["deployment_id"]
    assert (other["workload_key"], other["deployment_id"]) == ("sensor", sensor["id"])
    assert (other["devices"], other["pending"], other["problems"]) == (1, 0, 1)


def test_group_apps_stay_in_the_organization(client: TestClient, db_session: Session) -> None:
    _, headers, base, _ = _setup(client, db_session, 0)
    group = client.post(f"{base}/device-groups", headers=headers, json={"name": "Plant A"}).json()
    assert client.get(f"{base}/device-groups/{uuid.uuid4()}/apps", headers=headers).status_code == 404

    other = create_user(db_session, email="other@example.com")
    other_org, _ = create_org_with_owner(db_session, other, name="Other", slug="other")
    theirs = auth_header(client, "other@example.com")
    assert client.get(f"{base}/device-groups/{group['id']}/apps", headers=theirs).status_code == 404
    url = f"/api/v1/organizations/{other_org.id}/device-groups/{group['id']}/apps"
    assert client.get(url, headers=theirs).status_code == 404


def test_deploy_skips_devices_of_other_types(client: TestClient, db_session: Session) -> None:
    org, headers, base, (pi, jetson, untyped) = _setup(client, db_session, 3)
    types = {
        name: client.post(f"{base}/device-types", headers=headers, json={"name": name}).json()["id"]
        for name in ("Pi", "Jetson")
    }
    for device_id, name in ((pi, "Pi"), (jetson, "Jetson")):
        client.patch(f"{base}/devices/{device_id}", headers=headers, json={"device_type_id": types[name]})
    app = _image(client, org, headers, "camera")
    client.patch(f"{base}/artifacts/{app['id']}", headers=headers, json={"device_type_ids": [types["Pi"]]})

    created = deploy(client, org.id, headers, app, [pi, jetson, untyped])
    detail = client.get(f"{base}/deployments/{created['id']}", headers=headers).json()
    by_device = {row["device_id"]: row for row in detail["devices"]}
    assert by_device[pi]["status"] == "pending"
    assert by_device[jetson]["status"] == by_device[untyped]["status"] == "skipped"
    assert by_device[jetson]["last_error"] == "edge-1 is a Jetson; camera 1.0 is for Pi."
    assert by_device[untyped]["last_error"] == "edge-2 has no device type; camera 1.0 is for Pi."

    refused = client.post(
        f"{base}/deployments",
        headers=headers,
        json={"artifact_id": app["id"], "target": {"device_ids": [jetson]}},
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "device_type_mismatch"


def test_rollback_ignores_later_device_types(client: TestClient, db_session: Session) -> None:
    org, headers, base, (device,) = _setup(client, db_session, 1)
    old = _image(client, org, headers, "camera", "1.0")
    deploy(client, org.id, headers, old, [device])
    newer = deploy(client, org.id, headers, _image(client, org, headers, "camera", "2.0"), [device])
    other = client.post(f"{base}/device-types", headers=headers, json={"name": "Pi"}).json()["id"]
    client.patch(f"{base}/artifacts/{old['id']}", headers=headers, json={"device_type_ids": [other]})

    assert client.post(f"{base}/deployments/{newer['id']}/cancel", headers=headers).status_code == 200
    rolled = client.post(f"{base}/deployments/{newer['id']}/rollback", headers=headers)
    assert rolled.status_code == 201, rolled.text
    (row,) = client.get(f"{base}/devices/{device}/software", headers=headers).json()
    assert row["desired"]["version"] == "1.0"
