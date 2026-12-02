"""Stacks that use the device itself (devices, host paths, host network, privileged) need device types that allow it."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.kinds import (
    ArtifactKind,
    StackHostAccess,
    host_access_problem,
    stack_host_access,
    stack_host_needs,
    validate_artifact_spec,
)
from app.artifacts.stacks import compose_document
from app.core.exceptions import ValidationAppError
from app.devices.models import Device, DeviceType
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_stacks import _setup, fake_registry, stacks  # noqa: F401

CAMERA = {
    "name": "camera",
    "services": [
        {
            "name": "camera-app",
            "image": "camera-app:1.4",
            "devices": ["/dev/video0"],
            "binds": ["/opt/models/yolo:/models:ro"],
        }
    ],
}


def _device_type(db_session: Session, org, name: str, stack: dict | None = None) -> DeviceType:
    device_type = DeviceType(
        organization_id=org.id,
        name=name,
        slug=name.lower().replace(" ", "-"),
        capabilities={"stack": stack} if stack is not None else {},
        metadata_={},
    )
    db_session.add(device_type)
    db_session.commit()
    return device_type


def _save(client: TestClient, org, headers, body: dict, **fields):
    return client.post(f"/api/v1/organizations/{org.id}/artifacts/stacks", headers=headers, json={**body, **fields})


# ------------------------------------------------------------------ model
def test_host_access_fields_render_into_compose() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {
            "project_name": "p",
            "services": [
                {
                    "name": "a",
                    "image": "x:1",
                    "volumes": ["data:/data"],
                    "binds": ["/opt/models:/models:ro"],
                    "devices": ["/dev/ttyUSB0:/dev/ttyACM0:rw"],
                },
                {"name": "b", "image": "y:1", "network_mode": "host", "privileged": True},
                {"name": "c", "image": "z:1", "privileged": False},
            ],
        },
    )
    document = compose_document(spec)
    a, b, c = (document["services"][name] for name in "abc")
    assert a["volumes"] == ["data:/data", "/opt/models:/models:ro"]
    assert a["devices"] == ["/dev/ttyUSB0:/dev/ttyACM0:rw"]
    assert b["network_mode"] == "host" and b["privileged"] is True
    assert "privileged" not in c and "privileged" not in spec["services"][2]
    # Only named volumes are declared at the top.
    assert document["volumes"] == {"data": {}}
    assert stack_host_needs(spec) == [
        ("device", "/dev/ttyUSB0"),
        ("host_path", "/opt/models"),
        ("host_network", "b"),
        ("privileged", "b"),
    ]


@pytest.mark.parametrize(
    ("service", "message"),
    [
        ({"devices": ["video0"]}, "/dev/name"),
        ({"devices": ["/dev/../etc/passwd"]}, "/dev/name"),
        ({"binds": ["/:/host"]}, "whole file system"),
        ({"binds": ["relative:/x"]}, "/path/on/device"),
        ({"binds": ["/opt/a:/run/secrets/x"]}, "nothing can be mounted"),
        ({"binds": ["/opt/../etc:/x"]}, "/path/on/device"),
        ({"binds": ["/opt/models/${DIR}:/models"]}, "/path/on/device"),
        ({"binds": ["/opt/models:/$TARGET"]}, "/path/on/device"),
        ({"network_mode": "host", "ports": ["80:80"]}, "takes no ports"),
        ({"network_mode": "bridge"}, "host"),
    ],
)
def test_invalid_host_access_is_refused(service: dict, message: str) -> None:
    with pytest.raises(ValidationAppError) as raised:
        validate_artifact_spec(
            ArtifactKind.DOCKER_COMPOSE, {"project_name": "p", "services": [{"name": "a", "image": "x", **service}]}
        )
    assert message in raised.value.message


def test_allowlist_matching() -> None:
    access = StackHostAccess(devices=["/dev/video0", "/dev/ttyUSB*"], host_paths=["/opt/models/"])
    assert access.host_paths == ["/opt/models"]
    ok = [("device", "/dev/video0"), ("device", "/dev/ttyUSB3"), ("host_path", "/opt/models/yolo")]
    assert host_access_problem(ok, access, "Pi") is None
    assert "does not allow /dev/video1" in host_access_problem([("device", "/dev/video1")], access, "Pi")
    # A prefix is a directory, not a string prefix.
    assert "mounting /opt/models2" in host_access_problem([("host_path", "/opt/models2")], access, "Pi")
    assert "network" in host_access_problem([("host_network", "a")], access, "Pi")
    assert "privileged" in host_access_problem([("privileged", "a")], access, "Pi")
    # Nothing is allowed when unset or not valid.
    assert stack_host_access({}).devices == [] and stack_host_access({"stack": {"devices": ["x"]}}).devices == []


# -------------------------------------------------------------- device types
def test_device_type_stack_settings_are_validated(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    base = f"/api/v1/organizations/{org.id}/device-types"
    created = client.post(
        base,
        headers=headers,
        json={"name": "Pi 5", "capabilities": {"gpio": True, "stack": {"devices": ["/dev/video0"]}}},
    )
    assert created.status_code == 201, created.text
    assert created.json()["capabilities"] == {
        "gpio": True,
        "stack": {"devices": ["/dev/video0"], "host_paths": [], "host_network": False, "privileged": False},
    }
    bad = client.patch(
        f"{base}/{created.json()['id']}", headers=headers, json={"capabilities": {"stack": {"devices": ["video0"]}}}
    )
    assert bad.status_code == 422
    unknown = client.patch(
        f"{base}/{created.json()['id']}", headers=headers, json={"capabilities": {"stack": {"usb": True}}}
    )
    assert unknown.status_code == 422


def test_only_owners_and_admins_change_stack_host_access(client: TestClient, db_session: Session) -> None:
    org, owner_headers = _setup(client, db_session)
    developer = create_user(db_session, email="dev@example.com")
    add_member(db_session, org, developer, OrganizationRole.DEVELOPER)
    dev_headers = auth_header(client, "dev@example.com")
    base = f"/api/v1/organizations/{org.id}/device-types"
    stack = {"devices": ["/dev/video0"]}

    refused = client.post(base, headers=dev_headers, json={"name": "Pi 5", "capabilities": {"stack": stack}})
    assert refused.status_code == 403
    plain = client.post(base, headers=dev_headers, json={"name": "Pi 4", "capabilities": {"gpio": True}})
    assert plain.status_code == 201, plain.text

    created = client.post(base, headers=owner_headers, json={"name": "Pi 5", "capabilities": {"stack": stack}})
    assert created.status_code == 201, created.text
    url = f"{base}/{created.json()['id']}"
    widen = {"capabilities": {"stack": {**stack, "privileged": True}}}
    assert client.patch(url, headers=dev_headers, json=widen).status_code == 403
    # Other capabilities stay editable for developers while the stack settings do not change.
    same = client.patch(url, headers=dev_headers, json={"capabilities": {"gpio": True, "stack": stack}})
    assert same.status_code == 200, same.text
    assert client.patch(url, headers=owner_headers, json=widen).status_code == 200


# ------------------------------------------------------------------- saving
def test_save_needs_device_types_that_allow_the_access(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    no_types = _save(client, org, headers, CAMERA)
    assert no_types.status_code == 422 and no_types.json()["error"]["code"] == "host_access_not_allowed"

    pi = _device_type(db_session, org, "Pi 5", {"devices": ["/dev/video0"], "host_paths": ["/opt/models"]})
    nuc = _device_type(db_session, org, "NUC", {"devices": ["/dev/video0"]})
    refused = _save(client, org, headers, CAMERA, device_type_ids=[str(pi.id), str(nuc.id)])
    assert refused.status_code == 422
    assert "Device type NUC does not allow mounting /opt/models/yolo" in refused.json()["error"]["message"]

    saved = _save(client, org, headers, CAMERA, device_type_ids=[str(pi.id)])
    assert saved.status_code == 201, saved.text
    assert saved.json()["artifact"]["spec"]["services"][0]["devices"] == ["/dev/video0"]

    # Stacks that do not touch the device need no device type.
    plain = {"name": "plain", "services": [{"name": "web", "image": "nginx:1.27"}]}
    assert _save(client, org, headers, plain).status_code == 201


def test_host_network_warns_when_other_services_would_look_for_it(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    pi = _device_type(db_session, org, "Pi 5", {"host_network": True})
    body = {
        "name": "net",
        "services": [{"name": "dns", "image": "dns:1", "network_mode": "host"}, {"name": "web", "image": "web:1"}],
    }
    saved = _save(client, org, headers, body, device_type_ids=[str(pi.id)])
    assert saved.status_code == 201, saved.text
    assert [w["code"] for w in saved.json()["warnings"]] == ["host_network"]


# ------------------------------------------------------------------ deploys
def test_deploy_skips_devices_whose_type_does_not_allow_it(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    pi = _device_type(db_session, org, "Pi 5", {"devices": ["/dev/video0"], "host_paths": ["/opt/models"]})
    nuc = _device_type(db_session, org, "NUC", {})
    artifact = _save(client, org, headers, CAMERA, device_type_ids=[str(pi.id)]).json()["artifact"]
    allowed = Device(organization_id=org.id, name="pi-1", device_type_id=pi.id)
    other = Device(organization_id=org.id, name="nuc-1", device_type_id=nuc.id)
    untyped = Device(organization_id=org.id, name="bare-1")
    db_session.add_all([allowed, other, untyped])
    db_session.commit()

    url = f"/api/v1/organizations/{org.id}/deployments"
    only_refused = client.post(
        url, headers=headers, json={"artifact_id": artifact["id"], "target": {"device_ids": [str(other.id)]}}
    )
    assert only_refused.status_code == 422
    assert only_refused.json()["error"]["code"] == "host_access_not_allowed"
    assert "Device type NUC does not allow /dev/video0" in only_refused.json()["error"]["message"]

    mixed = client.post(
        f"{url}/preview",
        headers=headers,
        json={
            "artifact_id": artifact["id"],
            "target": {"device_ids": [str(allowed.id), str(other.id), str(untyped.id)]},
        },
    )
    assert mixed.status_code == 200, mixed.text
    reasons = {item["device_name"]: item.get("reason") for item in mixed.json()["devices"]}
    assert "does not allow /dev/video0" in reasons["nuc-1"]
    assert "no device type" in reasons["bare-1"]
    assert reasons["pi-1"] is None or "does not allow" not in reasons["pi-1"]
