"""MeteorHub apps with a USB stick: the device type's host access decides, before anything is ordered."""

# ruff: noqa: F811  (pytest fixtures imported from test_hub_api)
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.deployments.models import Deployment
from app.devices.models import DeviceType
from tests.test_hub_api import _device, _install, devices_finish, org, platform_tag  # noqa: F401

STICK = "/dev/serial/by-id/usb-Example_Zigbee_Stick_0001-if00-port0"
VALUES = {"serial_port": STICK, "adapter": "zstack", "web_password": "pair-me-123"}


def _typed_device(db_session: Session, organization, devices: list[str]):
    kind = DeviceType(
        organization_id=organization.id,
        name="Pi 5",
        slug="pi-5",
        family="raspberry-pi",
        capabilities={"stack": {"devices": devices}},
    )
    db_session.add(kind)
    db_session.commit()
    device = _device(db_session, organization)
    device.device_type_id = kind.id
    db_session.commit()
    return device


def test_stick_app_is_refused_where_the_device_type_does_not_allow_the_stick(
    client: TestClient, db_session: Session, org
) -> None:
    organization, headers = org
    untyped = _device(db_session, organization, "untyped")
    for device in (untyped, _typed_device(db_session, organization, ["/dev/video0"])):
        response = _install(client, organization, headers, device, VALUES, slug="zigbee2mqtt")
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "hub_host_access"
    # Nothing was ordered or stored: not the app, and not the broker or the bridge either.
    assert db_session.scalars(select(Deployment)).all() == []
    assert db_session.scalars(select(Artifact)).all() == []


def test_stick_app_installs_where_the_device_type_allows_the_stick(
    client: TestClient, db_session: Session, org
) -> None:
    organization, headers = org
    device = _typed_device(db_session, organization, ["/dev/serial/by-id/*"])
    response = _install(client, organization, headers, device, VALUES, slug="zigbee2mqtt")
    assert response.status_code == 201, response.text
    app = db_session.scalars(select(Artifact).where(Artifact.hub_app == "zigbee2mqtt")).one()
    (service,) = app.spec["services"]
    assert service["devices"] == [f"{STICK}:/dev/zigbee"]
    # The settings kept for updates hold no password.
    assert app.metadata_["hub_values"] == {"serial_port": STICK, "adapter": "zstack", "open_mqtt": "off"}


def test_home_assistant_needs_a_device_type_that_allows_the_devices_network(
    client: TestClient, db_session: Session, org
) -> None:
    organization, headers = org
    device = _typed_device(db_session, organization, [])
    values = {"web_password": "home-pass-123"}
    preview = f"/api/v1/organizations/{organization.id}/hub/apps/home-assistant/preview"
    fit = client.post(preview, headers=headers, json={"device_ids": [str(device.id)]}).json()["devices"][0]
    assert fit["can_install"] is False and "device's network" in fit["reason"]
    refused = _install(client, organization, headers, device, values, slug="home-assistant")
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "hub_device_unfit"
    assert "device's network" in refused.json()["error"]["message"]
    assert db_session.scalars(select(Deployment)).all() == []

    kind = db_session.get(DeviceType, device.device_type_id)
    kind.capabilities = {"stack": {"host_network": True}}
    db_session.commit()
    installed = _install(client, organization, headers, device, values, slug="home-assistant")
    assert installed.status_code == 201, installed.text
    assert [step["app"] for step in installed.json()["steps"]] == ["mosquitto", "home-assistant"]
