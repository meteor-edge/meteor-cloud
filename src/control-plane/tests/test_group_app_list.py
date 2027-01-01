"""The list of apps a device group should have, and installing from it by hand."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.audit.models import AuditEvent
from app.authorization.models import AccessBinding, ScopeType
from app.core.config import get_settings
from app.deployments.group_app_models import DeviceGroupApp
from app.deployments.models import Deployment
from app.deployments.secrets import DeploymentSecrets
from app.deployments.software_models import DeviceSoftware
from app.devices.models import Device
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user
from tests.deploy_helpers import deploy
from tests.test_device_group_apps import _image, _setup


class Fleet:
    def __init__(self, client: TestClient, session: Session, devices: int = 3, in_group: int = 2) -> None:
        self.client, self.session = client, session
        self.org, self.headers, self.base, self.ids = _setup(client, session, devices)
        self.group = self.post("/device-groups", {"name": "Plant A"})["id"]
        for device_id in self.ids[:in_group]:
            self.join(device_id)

    def call(self, method: str, path: str, body: dict | None = None, status: int = 200):
        response = self.client.request(method, self.base + path, headers=self.headers, json=body)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    def post(self, path: str, body: dict | None = None, status: int = 201):
        return self.call("POST", path, body, status)

    def join(self, device_id: str, group_id: str | None = None) -> None:
        self.call("PATCH", f"/devices/{device_id}", {"device_group_id": group_id or self.group})

    def image(self, version: str = "1.0", name: str = "camera") -> dict:
        return _image(self.client, self.org, self.headers, name, version)

    def to_group(self, artifact: dict, **extra) -> dict:
        body = {"artifact_id": artifact["id"], "target": {"group_ids": [self.group]}, **extra}
        return self.post("/deployments", body)

    def apps(self) -> list[dict]:
        return self.call("GET", f"/device-groups/{self.group}/apps")

    def states(self, device_id: str) -> dict[str, tuple[str, str]]:
        found = self.call("GET", f"/devices/{device_id}/group-apps")
        return {app["workload_key"]: (app["state"], app["version"]) for app in found["apps"]}

    def install(self, device_ids: list[str], key: str = "camera", status: int = 201) -> dict:
        return self.post(f"/device-groups/{self.group}/apps/{key}/install", {"device_ids": device_ids}, status)


@pytest.fixture()
def fleet(client: TestClient, db_session: Session) -> Fleet:
    return Fleet(client, db_session)


def test_a_device_that_joins_shows_what_it_misses_and_gets_nothing(fleet: Fleet) -> None:
    a, _, new = fleet.ids
    assert fleet.call("GET", f"/devices/{new}/group-apps") is None
    fleet.to_group(fleet.image())
    fleet.join(new)

    assert fleet.states(a) == {"camera": ("installed", "1.0")}
    assert fleet.states(new) == {"camera": ("missing", "1.0")}
    assert fleet.call("GET", f"/devices/{new}/software") == []
    (app,) = fleet.apps()
    assert (app["saved"], app["devices"], app["missing"]) == (True, 2, 1)
    (missing,) = fleet.call("GET", f"/device-groups/{fleet.group}/apps/camera/missing")
    assert (missing["device_id"], missing["reason"]) == (new, None)


def test_install_takes_the_settings_and_secrets_of_the_group(fleet: Fleet) -> None:
    new = fleet.ids[2]
    source = fleet.to_group(fleet.image(), overrides={"env": {"MODE": "fast"}}, secrets={"TOKEN": "s3cret"})
    fleet.join(new)
    result = fleet.install([new])
    assert result["skipped"] == []
    (deployment_id,) = result["deployment_ids"]
    made = fleet.call("GET", f"/deployments/{deployment_id}")
    assert made["overrides"] == source["overrides"] and made["spec"] == source["spec"]
    assert made["target"]["device_ids"] == [new] and made["target"]["group_ids"] == []
    secrets = DeploymentSecrets(fleet.session, get_settings()).values(uuid.UUID(deployment_id))
    assert secrets == {"TOKEN": "s3cret"}
    assert fleet.states(new) == {"camera": ("installed", "1.0")}
    # The list still points at the Deploy to the group.
    assert str(fleet.session.query(DeviceGroupApp).one().deployment_id) == source["id"]
    event = fleet.session.query(AuditEvent).filter_by(action="device_group.app_install").one()
    assert event.metadata_["deployment_ids"] == [deployment_id] and event.metadata_["device_count"] == 1


def test_a_device_on_another_version_can_take_the_one_of_the_group(fleet: Fleet) -> None:
    a = fleet.ids[0]
    old = fleet.image("1.0")
    fleet.to_group(fleet.image("2.0"))
    deploy(fleet.client, fleet.org.id, fleet.headers, old, [a])
    assert fleet.states(a) == {"camera": ("other_version", "2.0")}
    (app,) = fleet.apps()
    assert (app["version"], app["devices"], app["other_versions"], app["missing"]) == ("2.0", 2, 1, 0)
    fleet.install([a])
    assert fleet.states(a) == {"camera": ("installed", "2.0")}


def test_only_group_deploys_that_ask_for_it_are_saved(fleet: Fleet) -> None:
    deploy(fleet.client, fleet.org.id, fleet.headers, fleet.image(name="sensor"), fleet.ids[:1])
    fleet.to_group(fleet.image(), save_to_groups=False)
    assert [(app["workload_key"], app["saved"]) for app in fleet.apps()] == [("camera", False), ("sensor", False)]
    assert fleet.states(fleet.ids[0]) == {}


def test_add_and_remove_by_hand(fleet: Fleet) -> None:
    a, b, outside = fleet.ids
    made = deploy(fleet.client, fleet.org.id, fleet.headers, fleet.image(), [a])
    elsewhere = deploy(fleet.client, fleet.org.id, fleet.headers, fleet.image(name="sensor"), [outside])
    url = f"/device-groups/{fleet.group}/apps"
    fleet.post(url, {"deployment_id": elsewhere["id"]}, 404)
    (app,) = fleet.post(url, {"deployment_id": made["id"]})
    assert (app["saved"], app["devices"], app["missing"]) == (True, 1, 1)
    assert fleet.states(b) == {"camera": ("missing", "1.0")}

    fleet.call("DELETE", f"{url}/camera", status=204)
    fleet.call("DELETE", f"{url}/camera", status=404)
    (app,) = fleet.apps()
    assert (app["saved"], app["devices"]) == (False, 1)
    actions = {event.action for event in fleet.session.query(AuditEvent).all()}
    assert {"device_group.app_add", "device_group.app_remove"} <= actions


@pytest.mark.parametrize("how", ["cancel", "rollback"])
def test_calling_a_deploy_off_gives_the_list_its_earlier_version(fleet: Fleet, how: str) -> None:
    first = fleet.to_group(fleet.image("1.0"))
    for row in fleet.session.query(DeviceSoftware).all():
        row.installed_deployment_id, row.sync_status, row.health = row.desired_deployment_id, "in_sync", "healthy"
    second = fleet.to_group(fleet.image("2.0"))
    assert fleet.apps()[0]["version"] == "2.0"
    if how == "cancel":
        fleet.post(f"/deployments/{second['id']}/cancel", status=200)
    else:
        fleet.session.get(Deployment, uuid.UUID(second["id"])).status = "completed"
        fleet.session.commit()
        # One device going back does not change what the group should have.
        fleet.post(f"/deployments/{second['id']}/rollback?device_id={fleet.ids[0]}")
        assert fleet.states(fleet.ids[0]) == {"camera": ("other_version", "2.0")}
        fleet.post(f"/deployments/{second['id']}/rollback")
    (app,) = fleet.apps()
    assert (app["saved"], app["version"], app["other_versions"]) == (True, "1.0", 0)
    assert str(fleet.session.query(DeviceGroupApp).one().deployment_id) == first["id"]


def test_a_cancelled_first_deploy_leaves_the_list(fleet: Fleet) -> None:
    made = fleet.to_group(fleet.image())
    fleet.post(f"/deployments/{made['id']}/cancel", status=200)
    assert fleet.states(fleet.ids[0]) == {}


def _versions(fleet: Fleet) -> list[str]:
    return [app["version"] for app in fleet.apps() if app["saved"]]


def _finish(fleet: Fleet, deployment: dict, status: str = "completed") -> None:
    fleet.session.expire_all()
    fleet.session.get(Deployment, uuid.UUID(deployment["id"])).status = status
    if status == "completed":
        for row in fleet.session.query(DeviceSoftware).all():
            row.installed_deployment_id, row.sync_status, row.health = row.desired_deployment_id, "in_sync", "healthy"
    fleet.session.commit()


def test_versions_that_were_called_off_or_failed_are_passed_over(fleet: Fleet) -> None:
    _finish(fleet, fleet.to_group(fleet.image("1.0")))
    _finish(fleet, fleet.to_group(fleet.image("2.0")), "failed")
    third = fleet.to_group(fleet.image("3.0"))
    fourth = fleet.to_group(fleet.image("4.0"))
    fleet.post(f"/deployments/{fourth['id']}/cancel", status=200)
    assert _versions(fleet) == ["3.0"]
    fleet.post(f"/deployments/{third['id']}/cancel", status=200)
    assert _versions(fleet) == ["1.0"]


def test_cancelling_a_rollback_asks_for_the_newer_version_again(fleet: Fleet) -> None:
    _finish(fleet, fleet.to_group(fleet.image("1.0")))
    second = fleet.to_group(fleet.image("2.0"))
    _finish(fleet, second)
    (rollback,) = fleet.post(f"/deployments/{second['id']}/rollback")["deployments"]
    assert _versions(fleet) == ["1.0"]
    fleet.post(f"/deployments/{rollback['id']}/cancel", status=200)
    assert _versions(fleet) == ["2.0"]
    assert fleet.states(fleet.ids[0]) == {"camera": ("installed", "2.0")}


def test_failed_installs_and_uninstalls_do_not_count_as_having_the_app(fleet: Fleet) -> None:
    first = fleet.to_group(fleet.image("1.0"))
    rows = {str(row.device_id): row for row in fleet.session.query(DeviceSoftware).all()}
    rows[fleet.ids[0]].sync_status = "failed"
    rows[fleet.ids[1]].sync_status = "uninstalling"
    fleet.session.commit()
    assert fleet.states(fleet.ids[0]) == {"camera": ("failed", "1.0")}
    assert fleet.states(fleet.ids[1]) == {"camera": ("missing", "1.0")}
    (app,) = fleet.apps()
    assert (app["devices"], app["missing"]) == (1, 1)

    _finish(fleet, first)
    fleet.to_group(fleet.image("2.0"))
    for row in fleet.session.query(DeviceSoftware).all():
        row.sync_status = "rolled_back"
    fleet.session.commit()
    assert fleet.states(fleet.ids[0]) == {"camera": ("other_version", "2.0")}


def _can_uninstall(fleet: Fleet) -> None:
    for device in fleet.session.query(Device).all():
        device.metadata_ = {**(device.metadata_ or {}), "capabilities": {"actions": ["workload_uninstall"]}}
    for row in fleet.session.query(Deployment).all():
        row.status = "completed"
    fleet.session.commit()


def test_uninstalling_the_group_deploy_takes_the_app_off_the_list(fleet: Fleet) -> None:
    made = fleet.to_group(fleet.image())
    _can_uninstall(fleet)
    url = f"/deployments/{made['id']}/uninstall"
    # From one device: the group should still have it.
    fleet.post(f"{url}?device_id={fleet.ids[0]}", {"delete_data": False}, 202)
    assert [app["saved"] for app in fleet.apps()] == [True]
    fleet.post(url, {"delete_data": False}, 202)
    assert fleet.session.query(DeviceGroupApp).count() == 0


def test_a_phased_deploy_says_queued_and_offers_no_install(fleet: Fleet) -> None:
    fleet.to_group(fleet.image(), rollout={"strategy": "batched", "batch_size": 1})
    assert sorted(fleet.states(device)["camera"][0] for device in fleet.ids[:2]) == ["installed", "queued"]
    assert fleet.apps()[0]["missing"] == 0


def test_each_device_type_gets_its_own_build(client: TestClient, db_session: Session) -> None:
    fleet = Fleet(client, db_session, devices=4, in_group=1)
    pi, jetson, other = (fleet.post("/device-types", {"name": name})["id"] for name in ("Pi", "Jetson", "Other"))
    for device_id, type_id in zip(fleet.ids, (pi, pi, jetson, other), strict=True):
        fleet.call("PATCH", f"/devices/{device_id}", {"device_type_id": type_id})
    for_pi, for_jetson = fleet.image("2.0"), fleet.image("2.0-jetson")
    # Its own container name: on the group's list it is still the same app.
    renamed = {**db_session.get(Artifact, uuid.UUID(for_jetson["id"])).spec, "container_name": "camera-jetson"}
    db_session.get(Artifact, uuid.UUID(for_jetson["id"])).spec = renamed
    for artifact, type_id in ((for_pi, pi), (for_jetson, jetson)):
        fleet.call("PATCH", f"/artifacts/{artifact['id']}", {"device_type_ids": [type_id]})
    db_session.get(Artifact, uuid.UUID(for_jetson["id"])).version = "2.0"
    db_session.commit()
    fleet.to_group(for_pi)
    for device_id in fleet.ids[1:]:
        fleet.join(device_id)

    assert fleet.apps()[0]["missing"] == 2
    missing = {
        row["device_id"]: row["reason"]
        for row in fleet.call("GET", f"/device-groups/{fleet.group}/apps/camera/missing")
    }
    assert missing[fleet.ids[1]] is None and missing[fleet.ids[2]] is None
    assert "is a Other" in missing[fleet.ids[3]]

    result = fleet.install(fleet.ids[1:])
    assert [row["device_id"] for row in result["skipped"]] == [fleet.ids[3]]
    artifacts = {
        fleet.call("GET", f"/deployments/{deployment_id}")["artifact_id"] for deployment_id in result["deployment_ids"]
    }
    assert artifacts == {for_pi["id"], for_jetson["id"]}
    assert fleet.states(fleet.ids[2]) == {"camera": ("installed", "2.0")}
    fleet.install([fleet.ids[3]], status=422)


def test_install_is_for_enabled_devices_of_the_group(fleet: Fleet) -> None:
    fleet.to_group(fleet.image())
    assert fleet.install([fleet.ids[2]], status=422)["error"]["code"] == "group_devices_changed"
    fleet.install([fleet.ids[2]], key="nothing", status=404)
    fleet.install([], status=422)


def test_a_meteorhub_app_is_installed_from_its_form(fleet: Fleet) -> None:
    artifact = fleet.image()
    fleet.to_group(artifact)
    row = fleet.session.get(Artifact, uuid.UUID(artifact["id"]))
    row.hub_app, row.hub_version = "camera", "1.0"
    fleet.session.commit()
    fleet.join(fleet.ids[2])
    (app,) = fleet.call("GET", f"/devices/{fleet.ids[2]}/group-apps")["apps"]
    assert (app["hub_app"], app["state"]) == ("camera", "missing")
    assert fleet.install([fleet.ids[2]], status=422)["error"]["code"] == "install_from_hub"


def test_other_organizations_roles_and_groups(client: TestClient, db_session: Session, fleet: Fleet) -> None:
    fleet.to_group(fleet.image())
    other = create_user(db_session, email="other@example.com")
    create_org_with_owner(db_session, other, name="Other", slug="other")
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, fleet.org, viewer, OrganizationRole.VIEWER)
    operator = create_user(db_session, email="operator@example.com")
    membership = add_member(db_session, fleet.org, operator, OrganizationRole.OPERATOR)
    elsewhere = fleet.post("/device-groups", {"name": "Plant B"})["id"]
    db_session.add(
        AccessBinding(
            membership_id=membership.id, scope_type=ScopeType.DEVICE_GROUP.value, scope_id=uuid.UUID(elsewhere)
        )
    )
    db_session.commit()

    group, install = f"/device-groups/{fleet.group}/apps", {"device_ids": fleet.ids[:1]}
    for email, read, write in (("other", 404, 404), ("viewer", 200, 403), ("operator", 403, 403)):
        fleet.headers = auth_header(client, f"{email}@example.com")
        fleet.call("GET", group, status=read)
        fleet.call("GET", f"{group}/camera/missing", status=read)
        fleet.call("GET", f"/devices/{fleet.ids[0]}/group-apps", status=read)
        fleet.post(f"{group}/camera/install", install, write)
        fleet.call("DELETE", f"{group}/camera", status=write)
        fleet.post(group, {"deployment_id": str(uuid.uuid4())}, write)
