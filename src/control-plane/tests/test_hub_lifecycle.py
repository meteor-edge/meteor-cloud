# ruff: noqa: F811  (pytest fixtures imported from test_hub_api)
"""MeteorHub after the install: settings, passwords kept, update to a new catalog version, uninstall."""

from __future__ import annotations

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

import app.hub.catalog as hub_catalog
from app.artifacts.models import Artifact
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.core.exceptions import ConflictError
from app.deployments.models import Deployment, DeploymentDevice
from app.deployments.secrets import DeploymentSecrets
from app.deployments.service import DeploymentService
from app.deployments.software_models import DeviceSoftware
from app.deployments.software_schemas import SoftwareReportItem
from app.deployments.software_service import DeviceSoftwareService
from app.device_actions.models import DeviceAction
from app.devices.models import Device
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_hub_api import SAMPLE, _device, _install, _url, devices_finish, org, platform_tag  # noqa: F401

GATEWAY = "thingsboard-gateway"


@pytest.fixture
def test_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The shipped catalog, with an API key (a password field) on the gateway; edit() changes its manifest."""
    folder = tmp_path / "catalog"
    shutil.copytree(hub_catalog.CATALOG_DIR, folder)
    manifest = folder / GATEWAY / "app.toml"

    def edit(old: str, new: str) -> None:
        text = manifest.read_text()
        assert old in text
        manifest.write_text(text.replace(old, new, 1))
        hub_catalog.catalog.cache_clear()

    edit('secret_env = ["TB_GW_PASSWORD"]', 'secret_env = ["TB_GW_PASSWORD", "API_KEY"]')
    edit("[[form]]\n", '[[form]]\nname = "api_key"\nlabel = "API key"\ntype = "password"\n\n[[form]]\n')
    monkeypatch.setattr(hub_catalog, "CATALOG_DIR", folder)
    hub_catalog.catalog.cache_clear()
    yield edit
    hub_catalog.catalog.cache_clear()


def _can_uninstall(db_session: Session) -> None:
    for device in db_session.scalars(select(Device)):
        device.metadata_ = {"capabilities": {**device.metadata_["capabilities"], "actions": ["workload_uninstall"]}}
    db_session.commit()


def _finish(db_session: Session) -> None:
    """The device finished every Deploy (uninstall waits for that), and its agent can uninstall."""
    _can_uninstall(db_session)
    for deployment in db_session.scalars(select(Deployment)):
        deployment.status = "completed"
    db_session.commit()


def _secrets(db_session: Session, device, workload: str) -> dict[str, str]:
    row = db_session.scalar(
        select(DeviceSoftware).where(DeviceSoftware.device_id == device.id, DeviceSoftware.workload_key == workload)
    )
    return DeploymentSecrets(db_session, get_settings()).values(row.desired_deployment_id)


def test_settings_show_values_and_keep_passwords(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-1"}).status_code == 201
    detail = client.get(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}"), headers=headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["values"]["modbus_host"] == "modbus-sim" and "api_key" not in body["values"]
    assert body["passwords_set"] == ["api_key"]
    assert body["version"] == body["latest_version"] == hub_catalog.catalog()[GATEWAY].version

    # New settings, the API key left empty: the device keeps its key.
    changed = _install(client, organization, headers, device, {**body["values"], "modbus_host": "10.0.0.8"})
    assert changed.status_code == 201, changed.text
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-1"
    again = client.get(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}"), headers=headers).json()
    assert again["values"]["modbus_host"] == "10.0.0.8"
    # A new key replaces it.
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-2"}).status_code == 201
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-2"

    missing = client.get(_url(organization, f"/devices/{device.id}/apps/node-red"), headers=headers)
    assert missing.status_code == 404


def test_update_installs_the_new_version_with_the_same_settings(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-1"}).status_code == 201
    shipped = hub_catalog.catalog()[GATEWAY].version
    test_catalog(f'version = "{shipped}"', 'version = "9.9.9-1"')
    installed = client.get(_url(organization, "/installed"), headers=headers).json()
    gateway = next(item for item in installed if item["app"] == GATEWAY)
    assert (gateway["version"], gateway["latest_version"]) == (shipped, "9.9.9-1")

    updated = client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update"), headers=headers)
    assert updated.status_code == 201, updated.text
    assert [(s["app"], s["status"]) for s in updated.json()["steps"]][-1] == (GATEWAY, "installing")
    detail = client.get(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}"), headers=headers).json()
    assert detail["version"] == "9.9.9-1" and detail["values"]["modbus_host"] == "modbus-sim"
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-1"
    actions = [e.action for e in db_session.scalars(select(AuditEvent))]
    assert "hub.update" in actions

    # A new required field without a default: the update asks for settings.
    test_catalog('version = "9.9.9-1"', 'version = "9.9.9-2"')
    test_catalog(
        '[[form]]\nname = "api_key"',
        '[[form]]\nname = "site"\nlabel = "Site"\ntype = "string"\nrequired = true\n\n[[form]]\nname = "api_key"',
    )
    refused = client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update"), headers=headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "hub_settings_needed")


def test_an_update_keeps_the_defaults_it_was_installed_with(
    client: TestClient, db_session: Session, org, test_catalog
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    reading = {"tag": "level", "address": 1}
    values = {"device_name": "Tank", "modbus_host": "plc", "registers": [reading]}
    assert _install(client, organization, headers, device, values).status_code == 201
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}")
    before = client.get(url, headers=headers).json()["values"]
    port = next(f for f in hub_catalog.catalog()[GATEWAY].form if f.name == "modbus_port").default
    assert before["modbus_port"] == port and before["registers"][0].items() > reading.items()

    shipped = hub_catalog.catalog()[GATEWAY].version
    test_catalog(f'version = "{shipped}"', 'version = "9.9.9-1"')
    test_catalog(f"default = {port}", "default = 1502")
    # A column that is gone is no new setting to ask for.
    divider = '  { name = "divider", label = "Divide by", type = "number", min = 0.000001, default = 1 },\n'
    test_catalog(divider, "")
    test_catalog(", divider = 10 }", " }")
    del before["registers"][0]["divider"]
    assert client.post(f"{url}/update", headers=headers).status_code == 201
    after = client.get(url, headers=headers).json()
    assert after["version"] == "9.9.9-1" and after["values"] == before


@pytest.mark.deploys_running
def test_uninstall_removes_the_broker_and_bridge_only_when_unused(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/uninstall")
    old_agent = client.post(url, headers=headers, json={})
    assert (old_agent.status_code, old_agent.json()["error"]["code"]) == (422, "agent_update_needed")
    _can_uninstall(db_session)
    busy = client.post(url, headers=headers, json={})
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "hub_install_in_progress")
    _finish(db_session)
    removed = client.post(url, headers=headers, json={})
    assert removed.status_code == 202, removed.text
    assert removed.json()["removed"] == [GATEWAY, "meteor-bridge", "mosquitto"]
    # The device gets the orders in that order.
    orders = db_session.scalars(select(DeviceAction.workload_key).order_by(DeviceAction.created_at)).all()
    assert orders == ["hub-thingsboard-gateway", "hub-meteor-bridge", "hub-mosquitto"]
    rows = db_session.scalars(select(DeviceSoftware).where(DeviceSoftware.device_id == device.id)).all()
    assert {row.sync_status for row in rows} == {"uninstalling"}
    assert client.get(_url(organization, "/installed"), headers=headers).json() == []
    again = client.post(url, headers=headers, json={})
    assert again.json()["error"]["code"] == "hub_app_not_installed"
    hidden = client.post(_url(organization, f"/devices/{device.id}/apps/mosquitto/uninstall"), headers=headers, json={})
    assert hidden.json()["error"]["code"] == "hub_app_not_installable"
    assert "hub.uninstall" in [e.action for e in db_session.scalars(select(AuditEvent))]


def test_uninstall_keeps_what_another_app_needs(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    # A second app that needs the broker and the bridge: a copy of the gateway under another name.
    folder = hub_catalog.CATALOG_DIR / "second-gateway"
    shutil.copytree(hub_catalog.CATALOG_DIR / GATEWAY, folder)
    manifest = folder / "app.toml"
    text = manifest.read_text().replace('slug = "thingsboard-gateway"', 'slug = "second-gateway"', 1)
    text = text.replace('user = "tbgw"', 'user = "tbgw2"', 1)
    manifest.write_text(text)
    hub_catalog.catalog.cache_clear()
    assert _install(client, organization, headers, device).status_code == 201
    second = _install(client, organization, headers, device, slug="second-gateway")
    assert second.status_code == 201, second.text

    # A newer version that needs no bridge says nothing about the version that runs.
    needs = 'apps = ["mosquitto", "meteor-bridge"]'
    assert needs in text
    text = text.replace(needs, 'apps = ["mosquitto"]', 1)
    manifest.write_text("".join(line for line in text.splitlines(True) if not line.startswith("data = ")))
    hub_catalog.catalog.cache_clear()

    _finish(db_session)
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/uninstall")
    removed = client.post(url, headers=headers, json={})
    assert removed.status_code == 202, removed.text
    assert removed.json()["removed"] == [GATEWAY]
    left = {item["app"] for item in client.get(_url(organization, "/installed"), headers=headers).json()}
    assert left == {"second-gateway", "meteor-bridge", "mosquitto"}

    # This version needs no bridge. One that is being installed is for an app to come: the broker stays for it.
    again = _install(client, organization, headers, device, slug="second-gateway")
    assert again.status_code == 201, again.text
    _finish(db_session)
    bridge = db_session.get(Deployment, _software(db_session, device, "hub-meteor-bridge").desired_deployment_id)
    bridge.status = "in_progress"
    db_session.commit()
    url = _url(organization, f"/devices/{device.id}/apps/second-gateway/uninstall")
    removed = client.post(url, headers=headers, json={})
    assert removed.status_code == 202, removed.text
    assert removed.json()["removed"] == ["second-gateway"]


@pytest.mark.parametrize("gone", ["hub-mosquitto", "hub-thingsboard-gateway"])
def test_an_install_notices_an_uninstall_that_came_between(
    client: TestClient, db_session: Session, org, test_catalog, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    """Each Deploy of an install commits, so an uninstall can take the broker, or the app, before it is ordered."""
    organization, headers = org
    device = _device(db_session, organization)
    if gone != "hub-mosquitto":
        assert _install(client, organization, headers, device).status_code == 201
        _finish(db_session)
        bridge = _software(db_session, device, "hub-meteor-bridge")
        bridge.sync_status, bridge.health = "in_sync", "unhealthy"  # So it is deployed again.
        db_session.commit()
    real = DeploymentService.create_deployment

    def broker_goes(self, **kwargs):
        result = real(self, **kwargs)
        if "MeteorCloud Bridge" in kwargs["payload"].name:
            # In a session of its own, as another request has.
            with Session(db_session.get_bind()) as other:
                row = _software(other, device, gone)
                row.desired_deployment_id, row.sync_status = None, "uninstalling"
                other.commit()
        return result

    monkeypatch.setattr(DeploymentService, "create_deployment", broker_goes)
    refused = _install(client, organization, headers, device)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "hub_install_in_progress")
    db_session.expire_all()
    row = _software(db_session, device)
    assert row is None or row.desired_deployment_id is None
    monkeypatch.setattr(DeploymentService, "create_deployment", real)
    assert _install(client, organization, headers, device).status_code == 201


def test_only_owners_and_admins_uninstall(client: TestClient, db_session: Session, org, test_catalog) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    add_member(db_session, organization, create_user(db_session, email="op@example.com"), OrganizationRole.OPERATOR)
    operator = auth_header(client, "op@example.com")
    _finish(db_session)
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/uninstall")
    assert client.post(url, headers=operator, json={}).status_code == 403
    # An operator may update (a deploy).
    update = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update")
    assert client.post(update, headers=operator).status_code == 201
    assert len(db_session.scalars(select(Deployment)).all()) == 4


def test_update_needs_settings_it_does_not_know(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    """An install from before settings were kept: no update with defaults, until installed again."""
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    artifact = db_session.scalar(select(Artifact).where(Artifact.hub_app == GATEWAY))
    artifact.metadata_ = {key: value for key, value in artifact.metadata_.items() if key != "hub_values"}
    db_session.commit()
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update")
    refused = client.post(url, headers=headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "hub_settings_needed")

    # The same settings again render the same stack: the stored artifact now keeps them.
    assert _install(client, organization, headers, device).status_code == 201
    db_session.expire_all()
    assert len(db_session.scalars(select(Artifact).where(Artifact.hub_app == GATEWAY)).all()) == 1
    assert client.post(url, headers=headers).status_code == 201


def test_uninstall_keeps_the_broker_for_an_app_gone_from_the_catalog(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    folder = hub_catalog.CATALOG_DIR / "old-gateway"
    shutil.copytree(hub_catalog.CATALOG_DIR / GATEWAY, folder)
    manifest = folder / "app.toml"
    text = manifest.read_text().replace('slug = "thingsboard-gateway"', 'slug = "old-gateway"', 1)
    manifest.write_text(text.replace('user = "tbgw"', 'user = "tbgw-old"', 1))
    hub_catalog.catalog.cache_clear()
    assert _install(client, organization, headers, device).status_code == 201
    assert _install(client, organization, headers, device, slug="old-gateway").status_code == 201
    shutil.rmtree(folder)
    hub_catalog.catalog.cache_clear()

    _finish(db_session)
    removed = client.post(
        _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/uninstall"), headers=headers, json={}
    )
    assert removed.status_code == 202, removed.text
    assert removed.json()["removed"] == [GATEWAY]


def test_uninstall_is_all_or_nothing(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    _finish(db_session)
    real = DeploymentService.uninstall_deployment
    calls = []

    def second_fails(self, **kwargs):
        calls.append(kwargs["deployment_id"])
        if len(calls) == 2:
            raise ConflictError("uninstall_devices_changed", "The devices changed.")
        return real(self, **kwargs)

    monkeypatch.setattr(DeploymentService, "uninstall_deployment", second_fails)
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/uninstall")
    failed = client.post(url, headers=headers, json={})
    assert (failed.status_code, failed.json()["error"]["code"]) == (409, "uninstall_devices_changed")
    db_session.expire_all()
    rows = db_session.scalars(select(DeviceSoftware).where(DeviceSoftware.device_id == device.id)).all()
    assert "uninstalling" not in {row.sync_status for row in rows}
    assert db_session.scalars(select(DeviceAction)).all() == []
    monkeypatch.setattr(DeploymentService, "uninstall_deployment", real)
    assert client.post(url, headers=headers, json={}).json()["removed"] == [GATEWAY, "meteor-bridge", "mosquitto"]


def _software(db_session: Session, device, workload: str = "hub-thingsboard-gateway") -> DeviceSoftware:
    return db_session.scalar(
        select(DeviceSoftware).where(DeviceSoftware.device_id == device.id, DeviceSoftware.workload_key == workload)
    )


@pytest.mark.deploys_running
def test_roll_back_to_the_version_before(
    client: TestClient,
    db_session: Session,
    org,
    test_catalog,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-1"}).status_code == 201
    rollback_url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/rollback")
    # A first install has nothing to go back to.
    first = client.post(rollback_url, headers=headers)
    assert (first.status_code, first.json()["error"]["code"]) == (422, "hub_no_previous_version")

    _finish(db_session)
    row = _software(db_session, device)
    first_deployment = row.desired_deployment_id
    row.installed_deployment_id, row.sync_status = first_deployment, "in_sync"
    db_session.commit()
    shipped = hub_catalog.catalog()[GATEWAY].version
    test_catalog(f'version = "{shipped}"', 'version = "9.9.9-1"')
    updated = client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update"), headers=headers)
    assert updated.status_code == 201
    # Still installing: the device runs the old version, which is no failure yet.
    installing = client.get(_url(organization, "/installed"), headers=headers).json()
    assert next(i for i in installing if i["app"] == GATEWAY)["running_version"] is None
    busy = client.post(rollback_url, headers=headers)
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "hub_install_in_progress")
    _finish(db_session)
    # The new version failed its health check: the device went back on its own.
    row = _software(db_session, device)
    failed_deployment = row.desired_deployment_id
    row.installed_deployment_id, row.sync_status = first_deployment, "rolled_back"
    row.last_error = f"Rolled back to {shipped}: Health check failed"
    db_session.commit()

    installed = client.get(_url(organization, "/installed"), headers=headers).json()
    gateway = next(item for item in installed if item["app"] == GATEWAY)
    assert gateway["version"] == "9.9.9-1"
    assert gateway["running_version"] == gateway["previous_version"] == shipped
    assert gateway["last_error"].startswith("Rolled back to")

    # The same Deploy also reached another device, which keeps it.
    other = _device(db_session, organization, "pi-2")
    now = datetime.now(UTC)
    for deployment_id, previous in ((first_deployment, None), (failed_deployment, first_deployment)):
        db_session.add(
            DeploymentDevice(
                deployment_id=deployment_id,
                device_id=other.id,
                status="succeeded",
                activated_at=now,
                previous_deployment_id=previous,
            )
        )
    db_session.add(
        DeviceSoftware(
            organization_id=organization.id,
            device_id=other.id,
            workload_key=row.workload_key,
            kind=row.kind,
            desired_spec=row.desired_spec,
            desired_deployment_id=failed_deployment,
            installed_deployment_id=failed_deployment,
            sync_status="in_sync",
        )
    )
    db_session.commit()

    done = client.post(rollback_url, headers=headers)
    assert done.status_code == 201, done.text
    assert done.json()["version"] == shipped
    row = _software(db_session, device)
    assert str(row.desired_deployment_id) == done.json()["deployment_id"] != str(failed_deployment)
    restored = db_session.get(Deployment, row.desired_deployment_id)
    assert restored.target["device_ids"] == [str(device.id)]
    assert _software(db_session, other).desired_deployment_id == failed_deployment
    assert db_session.get(Artifact, restored.artifact_id).hub_version == shipped
    # The passwords the old version had come back with it.
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-1"
    assert "hub.rollback" in [e.action for e in db_session.scalars(select(AuditEvent))]


def _reported(db_session: Session, device, status: str) -> str:
    """The device reported on the gateway's newest Deploy; its id."""
    _finish(db_session)
    row = _software(db_session, device)
    db_session.scalar(
        select(DeploymentDevice).where(
            DeploymentDevice.deployment_id == row.desired_deployment_id, DeploymentDevice.device_id == device.id
        )
    ).status = status
    row.sync_status = "in_sync" if status == "succeeded" else "failed"
    if status == "succeeded":
        row.installed_deployment_id = row.desired_deployment_id
    db_session.commit()
    return str(row.desired_deployment_id)


def test_roll_back_goes_to_what_the_device_ran(client: TestClient, db_session: Session, org, test_catalog) -> None:
    """A changed password counts as an earlier state; a Deploy the device never got to does not."""
    organization, headers = org
    device = _device(db_session, organization)
    url = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/rollback")

    def shown() -> dict:
        items = client.get(_url(organization, "/installed"), headers=headers).json()
        return next(item for item in items if item["app"] == GATEWAY)

    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-1"}).status_code == 201
    _reported(db_session, device, "succeeded")
    # Replaced before the device got to it.
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-2"}).status_code == 201
    _finish(db_session)
    seen = shown()["deployment_id"]
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-3"}).status_code == 201
    _reported(db_session, device, "failed")
    # Not "went back": the device only said that it failed.
    assert shown()["running_version"] is None and shown()["previous_version"] == shown()["version"]

    stale = client.post(url, headers=headers, json={"deployment_id": seen})
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "hub_app_changed")
    done = client.post(url, headers=headers, json={"deployment_id": shown()["deployment_id"]})
    assert done.status_code == 201, done.text
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-1"

    # It runs k-1 again, as before k-2 and k-3: nothing else ever worked here.
    _reported(db_session, device, "succeeded")
    assert shown()["previous_version"] is None
    # A healthy device goes back too when only the password differs.
    assert _install(client, organization, headers, device, {**SAMPLE, "api_key": "k-4"}).status_code == 201
    _reported(db_session, device, "succeeded")
    _software(db_session, device).health = "healthy"
    db_session.commit()
    healthy = client.post(url, headers=headers)
    assert healthy.status_code == 201, healthy.text
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-1"


def test_roll_back_to_a_version_that_was_replaced_while_it_was_installed(
    client: TestClient, db_session: Session, org, test_catalog
) -> None:
    """The device finished it after the next one was ordered: it runs it, but its Deploy has no result."""
    organization, headers = org
    device = _device(db_session, organization)
    for key, status in (("k-1", "succeeded"), ("k-2", "updating"), ("k-3", "failed")):
        assert _install(client, organization, headers, device, {**SAMPLE, "api_key": key}).status_code == 201
        deployment = _reported(db_session, device, status)
        if key == "k-2":
            _software(db_session, device).installed_deployment_id = _software(db_session, device).desired_deployment_id
            db_session.commit()
    done = client.post(
        _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/rollback"),
        headers=headers,
        json={"deployment_id": deployment},
    )
    assert done.status_code == 201, done.text
    assert _secrets(db_session, device, "hub-thingsboard-gateway")["API_KEY"] == "k-2"


def test_roll_back_waits_for_an_uninstall_from_the_deployments_page(
    client: TestClient, db_session: Session, org, test_catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An uninstall locks the Deploy, then the device's row: a rollback must not hold the row by then."""
    organization, headers = org
    device = _device(db_session, organization)
    for key in ("k-1", "k-2"):
        assert _install(client, organization, headers, device, {**SAMPLE, "api_key": key}).status_code == 201
        _reported(db_session, device, "succeeded")
    real = DeploymentService._lock_deployment

    def uninstall_first(self, deployment_id):
        with Session(db_session.get_bind()) as other:
            other.execute(text("SET lock_timeout = '2s'"))
            assert real(DeploymentService(other), deployment_id) is not None
            rows = DeploymentService(other).software_rows
            row = rows.get_by_workload(device_id=device.id, workload_key="hub-thingsboard-gateway", for_update=True)
            row.desired_deployment_id, row.sync_status = None, "uninstalling"
            other.commit()
        return real(self, deployment_id)

    monkeypatch.setattr(DeploymentService, "_lock_deployment", uninstall_first)
    refused = client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/rollback"), headers=headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "hub_app_changed")
    db_session.expire_all()
    assert _software(db_session, device).desired_deployment_id is None


@pytest.mark.deploys_running
def test_a_report_waits_for_a_cancel(client: TestClient, db_session: Session, org, test_catalog) -> None:
    """A cancel locks the Deploy, then the device's row: a report must not hold the row by then."""
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    workload = "hub-thingsboard-gateway"
    report = SoftwareReportItem(workload_key=workload, sync_status="updating", health="unknown", progress_percent=40)
    engine, organization_id, device_id = db_session.get_bind(), organization.id, device.id
    deployment_id = _software(db_session, device).desired_deployment_id
    db_session.commit()

    def send() -> None:
        with Session(engine) as session:
            DeviceSoftwareService(session).apply_software_reports(
                organization_id=organization_id, device_id=device_id, reports=[report]
            )

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as cancel:
        cancel.execute(text("SET LOCAL lock_timeout = '2s'"))
        service = DeploymentService(cancel)
        assert service._lock_deployment(deployment_id) is not None
        with Session(engine) as other:  # a foreign key to the Deploy, as an install writes
            other.execute(text("SELECT id FROM deployments FOR KEY SHARE NOWAIT"))
        sent = pool.submit(send)
        blocked = text("SELECT count(*) FROM pg_locks WHERE NOT granted")
        for _ in range(100):
            if cancel.scalar(blocked):
                break
            time.sleep(0.05)
        assert cancel.scalar(blocked)
        assert service.software_rows.get_by_workload(device_id=device_id, workload_key=workload, for_update=True)
        cancel.commit()
        sent.result(timeout=10)
    db_session.expire_all()
    assert _software(db_session, device).progress_percent == 40


def test_roll_back_needs_install_rights(client: TestClient, db_session: Session, org, test_catalog) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, organization, viewer, OrganizationRole.VIEWER)
    refused = client.post(
        _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/rollback"),
        headers=auth_header(client, "viewer@example.com"),
    )
    assert refused.status_code == 403
    hidden = client.post(_url(organization, f"/devices/{device.id}/apps/mosquitto/rollback"), headers=headers)
    assert (hidden.status_code, hidden.json()["error"]["code"]) == (422, "hub_app_not_installable")


@pytest.mark.deploys_running
def test_one_install_at_a_time(client: TestClient, db_session: Session, org, test_catalog) -> None:
    """Clicking Install again while the first install runs starts no second one."""
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    again = _install(client, organization, headers, device)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "hub_install_in_progress")
    update = client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update"), headers=headers)
    assert update.status_code == 409
    app_deploys = [
        d for d in db_session.scalars(select(Deployment)) if db_session.get(Artifact, d.artifact_id).hub_app == GATEWAY
    ]
    assert len(app_deploys) == 1
    # Only this device's progress counts: once it is done here, the Deploy may still run elsewhere.
    (row,) = db_session.scalars(select(DeploymentDevice).where(DeploymentDevice.deployment_id == app_deploys[0].id))
    row.status = "succeeded"
    db_session.commit()
    repaired = _install(client, organization, headers, device)
    assert repaired.status_code == 201, repaired.text
    # Once the device is done (or the deployment cancelled), installing again works: a repair or new settings.
    _finish(db_session)
    assert _install(client, organization, headers, device).status_code == 201
    # Another app on the same device is not held up by it.
    assert _install(client, organization, headers, device, {}, slug="node-red").status_code != 409
