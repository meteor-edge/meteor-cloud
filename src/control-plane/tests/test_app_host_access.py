"""Run an app (a single container) that uses the device itself: the same host access rules as stacks."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, docker_host_needs, host_needs, validate_artifact_spec
from app.artifacts.models import Artifact
from app.core.exceptions import ValidationAppError
from app.deployments.models import Deployment
from app.devices.models import Device
from tests.test_registry import _setup, registry  # noqa: F401
from tests.test_registry_catalog import FakeRegistry
from tests.test_registry_device_pull import _device, fake  # noqa: F401
from tests.test_stack_host_access import _device_type

# The Pi camera meter reader: what it needs of the device, and its own settings.
METER_READER = {
    "image": "meter-reader:arm64",
    "registry": None,
    "name": "meter-reader",
    "ports": ["8090:8080"],
    "env": {"CAMERA_SOURCE": "/dev/video0", "CAMERA_BACKEND": "picamera2"},
    "volumes": ["data:/var/lib/app"],
    "devices": ["/dev/video0", "/dev/video1"],
    "binds": ["/run/udev:/run/udev:ro"],
    "privileged": True,
}
PI_CAMERA = {"devices": ["/dev/video*"], "host_paths": ["/run/udev"], "privileged": True}


def _run(client: TestClient, org, headers, device_id: str, **body):
    return client.post(
        f"/api/v1/organizations/{org.id}/devices/{device_id}/apps/run",
        headers=headers,
        json={**METER_READER, **body},
    )


def _typed_device(client: TestClient, db: Session, org, headers, stack: dict | None, name: str = "pi-cam"):
    device_id, device_headers = _device(client, org, headers, name, "aa:bb:cc:dd:ee:" + uuid.uuid4().hex[:2])
    if stack is not None:
        device_type = _device_type(db, org, f"Pi {name}", stack)
        device = db.get(Device, uuid.UUID(device_id))
        assert device is not None
        device.device_type_id = device_type.id
        db.commit()
    return device_id, device_headers


def _error(response) -> tuple[int, str, str]:
    error = response.json()["error"]
    return response.status_code, error["code"], error["message"]


# ------------------------------------------------------------------ model
def test_a_container_takes_the_stack_host_access_fields() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER,
        {
            "container_name": "meter-reader",
            "image": "meter-reader:arm64",
            "volumes": ["data:/var/lib/app"],
            "devices": ["/dev/video0", "/dev/ttyUSB0:/dev/ttyACM0:rw"],
            "binds": ["/run/udev:/run/udev:ro"],
            "privileged": True,
        },
    )
    assert spec["binds"] == ["/run/udev:/run/udev:ro"] and spec["volumes"] == ["data:/var/lib/app"]
    assert docker_host_needs(spec) == [
        ("device", "/dev/video0"),
        ("device", "/dev/ttyUSB0"),
        ("host_path", "/run/udev"),
        ("privileged", "meter-reader"),
    ]
    assert host_needs("docker", spec) == docker_host_needs(spec) and host_needs("systemd", spec) == []
    # Specs that use none of it keep their shape (they are signed and compared).
    plain = validate_artifact_spec(ArtifactKind.DOCKER, {"container_name": "web", "image": "nginx:1.27"})
    assert plain is not None and not {"devices", "binds", "privileged"} & plain.keys()
    assert docker_host_needs(plain) == []


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"devices": ["video0"]}, "/dev/name"),
        ({"devices": ["/dev/../etc/passwd"]}, "/dev/name"),
        ({"binds": ["/:/host"]}, "whole file system"),
        ({"binds": ["/./:/host"]}, "/path/on/device"),
        ({"binds": ["/run:/run"]}, "nothing can be mounted at /run"),
        ({"binds": ["/opt/a:/run/secrets/x"]}, "nothing can be mounted"),
        ({"binds": ["relative:/x"]}, "/path/on/device"),
        ({"binds": ["/opt/models/${MODEL}:/models"]}, "write the paths out"),
        # A host path is not a volume, and a volume is not a host path.
        ({"volumes": ["/run/udev:/run/udev"]}, "name:/path"),
        ({"binds": ["data:/var/lib/app"]}, "/path/on/device"),
        # A volume at /dev/video0 is an empty directory, not the camera.
        ({"volumes": ["video0:/dev/video0"]}, "give host devices in devices"),
        ({"volumes": ["data:/data"], "binds": ["/opt/data:/data"]}, "both mounted at /data"),
    ],
)
def test_invalid_host_access_is_refused(fields: dict, message: str) -> None:
    with pytest.raises(ValidationAppError) as raised:
        validate_artifact_spec(ArtifactKind.DOCKER, {"container_name": "a", "image": "x:1", **fields})
    assert message in raised.value.message


# ------------------------------------------------------------- run an app
def test_the_meter_reader_runs_on_a_pi_that_allows_the_camera(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(registry, db_session)
    device_id, device_headers = _typed_device(registry, db_session, org, headers, PI_CAMERA)
    response = _run(registry, org, headers, device_id)
    assert response.status_code == 201, response.text

    (item,) = registry.get("/api/v1/agent/software", headers=device_headers).json()
    spec = item["spec"]
    assert spec["image"] == "meter-reader:arm64" and spec["container_name"] == "meter-reader"
    assert spec["devices"] == ["/dev/video0", "/dev/video1"]
    assert spec["binds"] == ["/run/udev:/run/udev:ro"]
    assert spec["privileged"] is True
    assert spec["env"] == {"CAMERA_SOURCE": "/dev/video0", "CAMERA_BACKEND": "picamera2"}
    assert spec["ports"] == ["8090:8080"]
    # Volumes stay named volumes; the camera is not one of them.
    assert spec["volumes"] == ["data:/var/lib/app"]

    (app,) = registry.get(f"/api/v1/organizations/{org.id}/devices/{device_id}/apps/deployed", headers=headers).json()
    assert app["spec"]["devices"] == ["/dev/video0", "/dev/video1"]


def test_a_device_type_that_only_allows_serial_ports_refuses_the_camera(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(registry, db_session)
    device_id, _ = _typed_device(registry, db_session, org, headers, {"devices": ["/dev/ttyUSB*"]})
    refused = _run(registry, org, headers, device_id, binds=[], privileged=False)
    status, code, message = _error(refused)
    assert (status, code) == (422, "host_access_not_allowed")
    assert "does not allow /dev/video0" in message and "host access settings" in message
    # A refused run leaves no artifact or Deploy behind.
    assert db_session.scalars(select(Deployment)).all() == []
    assert db_session.scalars(select(Artifact)).all() == []


@pytest.mark.parametrize(
    ("stack", "body", "missing"),
    [
        (None, {}, "has no device type"),
        ({}, {}, "does not allow /dev/video0"),
        ({**PI_CAMERA, "host_paths": []}, {}, "does not allow mounting /run/udev"),
        ({**PI_CAMERA, "privileged": False}, {}, "does not allow privileged containers"),
    ],
)
def test_each_setting_must_be_allowed(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
    stack: dict | None,
    body: dict,
    missing: str,
) -> None:
    org, headers = _setup(registry, db_session)
    device_id, _ = _typed_device(registry, db_session, org, headers, stack)
    status, code, message = _error(_run(registry, org, headers, device_id, **body))
    assert (status, code) == (422, "host_access_not_allowed") and missing in message


def test_a_bind_of_the_whole_file_system_is_refused(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(registry, db_session)
    # Even a device type that allows every path under / cannot allow / itself.
    device_id, _ = _typed_device(registry, db_session, org, headers, {**PI_CAMERA, "host_paths": ["/"]})
    refused = _run(registry, org, headers, device_id, binds=["/:/host"])
    assert refused.status_code == 422
    assert "whole file system" in refused.text
    assert db_session.scalars(select(Deployment)).all() == []


def test_an_app_without_host_access_needs_no_device_type(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(registry, db_session)
    device_id, _ = _typed_device(registry, db_session, org, headers, None)
    plain = _run(registry, org, headers, device_id, devices=[], binds=[], privileged=False)
    assert plain.status_code == 201, plain.text


def test_an_agent_that_cannot_pass_them_on_is_refused(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(registry, db_session)
    device_id, device_headers = _typed_device(registry, db_session, org, headers, PI_CAMERA)
    heartbeat = registry.post(
        "/api/v1/agent/heartbeat",
        headers=device_headers,
        json={"capabilities": {"docker": True, "deploy_kinds": ["docker"], "deploy_features": ["run_options"]}},
    )
    assert heartbeat.status_code == 200, heartbeat.text
    # It would start the container without the camera.
    status, code, _ = _error(_run(registry, org, headers, device_id))
    assert (status, code) == (422, "agent_update_needed")


def test_redeploy_keeps_or_changes_the_host_access(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(registry, db_session)
    device_id, device_headers = _typed_device(registry, db_session, org, headers, PI_CAMERA)
    assert _run(registry, org, headers, device_id).status_code == 201
    url = f"/api/v1/organizations/{org.id}/devices/{device_id}/apps/meter-reader/redeploy"

    kept = registry.post(url, headers=headers, json={"env": {"CAMERA_SOURCE": "/dev/video1"}})
    assert kept.status_code == 201, kept.text
    (item,) = registry.get("/api/v1/agent/software", headers=device_headers).json()
    assert item["spec"]["devices"] == ["/dev/video0", "/dev/video1"] and item["spec"]["privileged"] is True

    changed = registry.post(url, headers=headers, json={"privileged": False, "devices": ["/dev/video0"]})
    assert changed.status_code == 201, changed.text
    (item,) = registry.get("/api/v1/agent/software", headers=device_headers).json()
    assert item["spec"]["devices"] == ["/dev/video0"] and "privileged" not in item["spec"]

    refused = registry.post(url, headers=headers, json={"devices": ["/dev/i2c-1"]})
    assert _error(refused)[:2] == (422, "host_access_not_allowed")
