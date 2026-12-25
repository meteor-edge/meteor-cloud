"""MeteorHub API: browse, check devices, install (with the broker and the bridge), list installs."""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Application
from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.artifacts.repository import ArtifactRepository
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.core.secretbox import unseal
from app.deployments.models import Deployment, DeploymentSecret
from app.deployments.software_models import DeviceSoftware
from app.devices.models import Device
from app.hub.catalog import CATALOG_DIR, catalog
from app.hub.models import HubLocalLogin
from app.hub.service import HubService, hub_architecture
from app.registry.images import RegistryImages
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user
from tests.storage import InMemoryObjectStorage
from tests.test_registry_catalog import FakeRegistry

CAPS = {
    "docker": True,
    "deploy_kinds": ["docker", "docker_compose"],
    "deploy_features": ["compose_secrets", "local_bus", "run_options"],
}
SAMPLE = json.loads((CATALOG_DIR / "thingsboard-gateway" / "test" / "sample-config.json").read_text())


@pytest.fixture(autouse=True)
def platform_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "hub_platform_image_tag", "1.2.3")


@pytest.fixture(autouse=True)
def devices_finish(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each install's Deploys finish at once, as if the device were quick, so a test can install again.

    A second install while one still runs is refused; mark a test ``deploys_running`` to keep them running.
    """
    if request.node.get_closest_marker("deploys_running"):
        return
    original = HubService._install

    def install(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        for step in result.steps:
            if step.deployment is not None:
                self.session.get(Deployment, step.deployment.id).status = "completed"
        self.session.commit()
        return result

    monkeypatch.setattr(HubService, "_install", install)


@pytest.fixture
def org(client: TestClient, db_session: Session):
    owner = create_user(db_session, email="owner@example.com")
    organization, _ = create_org_with_owner(db_session, owner, slug="acme")
    return organization, auth_header(client, "owner@example.com")


def _device(db_session: Session, org, name: str = "pi-1", *, architecture: str = "aarch64", caps=None) -> Device:
    device = Device(
        organization_id=org.id,
        name=name,
        architecture=architecture,
        metadata_={"capabilities": CAPS if caps is None else caps},
    )
    db_session.add(device)
    db_session.commit()
    return device


def _url(org, path: str) -> str:
    return f"/api/v1/organizations/{org.id}/hub{path}"


def _install(client: TestClient, org, headers, device: Device, values=None, slug: str = "thingsboard-gateway"):
    return client.post(
        _url(org, f"/apps/{slug}/install"),
        headers=headers,
        json={"device_id": str(device.id), "values": SAMPLE if values is None else values},
    )


@pytest.mark.parametrize(
    ("reported", "expected"),
    [("x86_64", "amd64"), ("aarch64", "arm64"), ("armv7l", "armv7"), ("armv6l", ""), ("i686", ""), (None, None)],
)
def test_device_architectures_map_to_the_catalog(reported, expected) -> None:
    assert hub_architecture(reported) == expected


def test_the_catalog_is_listed_with_icons_and_details(client: TestClient, org) -> None:
    organization, headers = org
    apps = client.get(_url(organization, "/apps"), headers=headers)
    assert apps.status_code == 200, apps.text
    by_slug = {app["slug"]: app for app in apps.json()}
    assert {"mosquitto", "meteor-bridge", "thingsboard-gateway"} <= set(by_slug)
    gateway = by_slug["thingsboard-gateway"]
    assert gateway["requires_apps"] == ["mosquitto", "meteor-bridge"]
    assert gateway["sends_data"] is True and gateway["hidden"] is False
    assert gateway["icon"].startswith("data:image/svg+xml;base64,")
    # Apps that come with others are listed last.
    assert [app["hidden"] for app in apps.json()] == sorted(app["hidden"] for app in apps.json())

    detail = client.get(_url(organization, "/apps/thingsboard-gateway"), headers=headers).json()
    assert "Modbus" in detail["readme"] and detail["license_text"]
    assert [field["name"] for field in detail["form"]][:2] == ["device_name", "modbus_host"]
    missing = client.get(_url(organization, "/apps/nope"), headers=headers)
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "hub_app_not_found")


def test_preview_says_which_devices_fit(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    good = _device(db_session, organization)
    old = _device(db_session, organization, "old-agent", caps={"docker": True, "deploy_kinds": ["docker_compose"]})
    armv6 = _device(db_session, organization, "pi-zero", architecture="armv6l")
    no_docker = _device(db_session, organization, "no-docker", caps={**CAPS, "docker_compose": False})
    response = client.post(
        _url(organization, "/apps/thingsboard-gateway/preview"),
        headers=headers,
        json={"device_ids": [str(d.id) for d in (good, old, armv6, no_docker)]},
    )
    assert response.status_code == 200, response.text
    fits = {item["device_name"]: item for item in response.json()["devices"]}
    assert fits["pi-1"]["can_install"] is True and fits["pi-1"]["reason"] is None
    assert "too old" in fits["old-agent"]["reason"]
    assert "armv6l" in fits["pi-zero"]["reason"]
    assert "docker_compose" in fits["no-docker"]["reason"]
    assert not any(fits[name]["can_install"] for name in ("old-agent", "pi-zero", "no-docker"))


def test_install_brings_the_broker_and_the_bridge(
    client: TestClient, db_session: Session, org, object_storage: InMemoryObjectStorage
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    response = _install(client, organization, headers, device)
    assert response.status_code == 201, response.text
    steps = response.json()["steps"]
    assert [(s["app"], s["status"]) for s in steps] == [
        ("mosquitto", "installing"),
        ("meteor-bridge", "installing"),
        ("thingsboard-gateway", "installing"),
    ]

    artifacts = {a.hub_app: a for a in db_session.scalars(select(Artifact)).all()}
    assert set(artifacts) == {"mosquitto", "meteor-bridge", "thingsboard-gateway"}
    gateway = artifacts["thingsboard-gateway"]
    shipped = catalog()["thingsboard-gateway"].version
    assert gateway.hub_version == shipped and gateway.version.startswith(f"{shipped}+")
    assert gateway.spec["local_bus"] is True
    bundle = zipfile.ZipFile(io.BytesIO(object_storage.objects[gateway.storage_key][0]))
    assert "external: true" in bundle.read("compose.yaml").decode()
    modbus = json.loads(bundle.read("modbus.json"))
    assert modbus["master"]["slaves"][0]["host"] == "modbus-sim"
    # The bridge sends as the hub's application, made on the first install.
    assert artifacts["meteor-bridge"].spec["meteorcloud"]["application"] == "meteorhub-bridge"
    (application,) = db_session.scalars(select(Application)).all()
    assert application.permissions["publish"] == ["things.**", "bridge.status"]

    # Passwords are sealed in the database and never in the stored stacks.
    logins = db_session.scalars(select(HubLocalLogin)).all()
    assert {row.username for row in logins} == {app.local_bus.user for app in catalog().values() if app.local_bus}
    passwords = [
        unseal(get_settings(), row.sealed_password, context=HubService._login_context(organization.id, row.username))
        for row in logins
    ]
    assert all(passwords)
    for artifact in artifacts.values():
        stored = object_storage.objects[artifact.storage_key][0]
        if artifact.file_name.endswith(".zip"):
            archive = zipfile.ZipFile(io.BytesIO(stored))
            stored = b"\n".join(archive.read(name) for name in archive.namelist())
        assert b"services:" in stored
        assert not [password for password in passwords if password.encode() in stored]
    deployments = db_session.scalars(select(Deployment)).all()
    assert len(deployments) == 3
    gateway_deploy = next(d for d in deployments if d.artifact_id == gateway.id)
    secrets = db_session.scalars(
        select(DeploymentSecret.name).where(DeploymentSecret.deployment_id == gateway_deploy.id)
    ).all()
    assert secrets == ["TB_GW_PASSWORD"]

    # The agent may mint the bridge's token: its desired software names the application.
    bridge_row = db_session.scalar(select(DeviceSoftware).where(DeviceSoftware.workload_key == "hub-meteor-bridge"))
    assert bridge_row.desired_spec["meteorcloud"]["application"] == "meteorhub-bridge"
    assert bridge_row.desired_spec["local_bus"] is True

    # Hub stacks are not the organization's own artifacts.
    listed = client.get(f"/api/v1/organizations/{organization.id}/artifacts", headers=headers).json()
    assert listed["total"] == 0
    events = {e.action for e in db_session.scalars(select(AuditEvent)).all()}
    assert {"hub.install", "artifact.create", "application.create", "deployment.create"} <= events


def test_a_second_app_install_reuses_the_broker_and_bridge(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    other = {**SAMPLE, "device_name": "Boiler 2", "modbus_host": "10.0.0.7"}
    again = _install(client, organization, headers, device, other)
    assert again.status_code == 201, again.text
    assert [(s["app"], s["status"]) for s in again.json()["steps"]] == [
        ("mosquitto", "installed"),
        ("meteor-bridge", "installed"),
        ("thingsboard-gateway", "installing"),
    ]
    assert len(db_session.scalars(select(Artifact).where(Artifact.hub_app == "mosquitto")).all()) == 1
    assert len(db_session.scalars(select(Artifact).where(Artifact.hub_app == "thingsboard-gateway")).all()) == 2
    # Same settings again: the same artifact, deployed again (a repair, or new passwords).
    same = _install(client, organization, headers, device, other)
    assert same.status_code == 201, same.text
    assert [s["status"] for s in same.json()["steps"]] == ["installed", "installed", "installing"]
    assert len(db_session.scalars(select(Artifact).where(Artifact.hub_app == "thingsboard-gateway")).all()) == 2

    # A second device in the organization gets the very same broker and bridge.
    second = _device(db_session, organization, "pi-2")
    assert _install(client, organization, headers, second).status_code == 201
    assert len(db_session.scalars(select(Artifact).where(Artifact.hub_app == "meteor-bridge")).all()) == 1
    # One broker login per catalog app, made once for the organization.
    assert len(db_session.scalars(select(HubLocalLogin)).all()) == sum(1 for a in catalog().values() if a.local_bus)

    installed = client.get(_url(organization, "/installed"), headers=headers).json()
    assert sorted((i["device_name"], i["app"]) for i in installed) == [
        ("pi-1", "meteor-bridge"),
        ("pi-1", "mosquitto"),
        ("pi-1", "thingsboard-gateway"),
        ("pi-2", "meteor-bridge"),
        ("pi-2", "mosquitto"),
        ("pi-2", "thingsboard-gateway"),
    ]
    only = client.get(_url(organization, f"/installed?device_id={second.id}"), headers=headers).json()
    assert {i["device_name"] for i in only} == {"pi-2"}
    assert all(i["version"] == i["latest_version"] for i in only)


def test_bad_installs_are_refused_before_anything_is_stored(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    bad = _install(client, organization, headers, device, {**SAMPLE, "modbus_port": 70000})
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "hub_form_invalid")
    assert "modbus_port" in bad.json()["error"]["message"]
    hidden = _install(client, organization, headers, device, {}, slug="mosquitto")
    assert hidden.json()["error"]["code"] == "hub_app_not_installable"
    armv6 = _device(db_session, organization, "pi-zero", architecture="armv6l")
    unfit = _install(client, organization, headers, armv6)
    assert (unfit.status_code, unfit.json()["error"]["code"]) == (422, "hub_device_unfit")
    assert db_session.scalars(select(Artifact)).all() == []
    assert db_session.scalars(select(Deployment)).all() == []


def test_a_workload_of_the_same_name_is_not_replaced(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    stack = {"name": "hub-mosquitto", "services": [{"name": "x", "image": "nginx:1.27"}]}
    saved = client.post(f"/api/v1/organizations/{organization.id}/artifacts/stacks", headers=headers, json=stack)
    assert saved.status_code == 201, saved.text
    deploy = client.post(
        f"/api/v1/organizations/{organization.id}/deployments",
        headers=headers,
        json={"artifact_id": saved.json()["artifact"]["id"], "target": {"device_ids": [str(device.id)]}},
    )
    assert deploy.status_code == 201, deploy.text
    response = _install(client, organization, headers, device)
    assert (response.status_code, response.json()["error"]["code"]) == (409, "hub_name_taken")


def test_a_broken_broker_is_installed_again(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    broker = db_session.scalar(select(DeviceSoftware).where(DeviceSoftware.workload_key == "hub-mosquitto"))
    broker.sync_status, broker.health = "in_sync", "unhealthy"
    db_session.commit()
    again = _install(client, organization, headers, device)
    assert [s["status"] for s in again.json()["steps"]] == ["installing", "installed", "installing"]


def test_platform_images_need_a_release_tag(
    client: TestClient, db_session: Session, org, monkeypatch: pytest.MonkeyPatch
) -> None:
    organization, headers = org
    monkeypatch.setattr(get_settings(), "hub_platform_image_tag", "")
    device = _device(db_session, organization)
    response = _install(client, organization, headers, device)
    assert response.json()["error"]["code"] == "hub_device_unfit"
    assert "HUB_PLATFORM_IMAGE_TAG" in response.json()["error"]["message"]


def test_images_built_on_the_server_come_from_its_registry(
    client: TestClient, db_session: Session, org, monkeypatch: pytest.MonkeyPatch
) -> None:
    organization, headers = org
    settings, registry = get_settings(), FakeRegistry()
    monkeypatch.setattr(settings, "hub_platform_image_tag", "")
    monkeypatch.setattr(settings, "registry_provider", "distribution")
    monkeypatch.setattr(settings, "registry_public_host", "registry.example.com")
    for module in ("catalog", "images"):
        monkeypatch.setattr(f"app.registry.{module}.registry_client", lambda session, settings: registry)
    device = _device(db_session, organization)
    assert "make up" in _install(client, organization, headers, device).json()["error"]["message"]

    apps = {"meteor-bridge": "meteor-bridge", "hub-tb-gateway": "thingsboard-gateway"}
    versions = {name: catalog()[slug].version for name, slug in apps.items()}

    def push(seed: str) -> None:
        for name, version in versions.items():
            registry.push(f"hub/{name}", version, seed)
            registry.push(f"hub/{name}", "sha256:" + seed * 64, seed)  # found by digest too

    registry.push("hub/meteor-bridge", "0.0.1-1")  # of an older MeteorCloud: not what this one ships
    registry.push("hub/hub-tb-gateway", "0.0.1-1")
    assert "make up" in _install(client, organization, headers, device).json()["error"]["message"]
    push("a")
    # The agent must be able to sign in for a Compose pull.
    assert _install(client, organization, headers, device).status_code == 422
    device.metadata_ = {"capabilities": {**CAPS, "deploy_features": [*CAPS["deploy_features"], "compose_registry"]}}
    db_session.commit()
    installed = _install(client, organization, headers, device)
    assert installed.status_code == 201, installed.text

    def bridge_images(response) -> list[str]:
        step = next(s for s in response.json()["steps"] if s["app"] == "meteor-bridge")
        return db_session.get(Deployment, uuid.UUID(step["deployment"]["id"])).spec["registry_images"]

    image = f"registry.example.com/hub/meteor-bridge:{versions['meteor-bridge']}"
    assert bridge_images(installed) == [f"{image}@sha256:{'a' * 64}"]
    # Built again from changed source: the next install brings the new image.
    push("b")
    assert bridge_images(_install(client, organization, headers, device)) == [f"{image}@sha256:{'b' * 64}"]
    # Release images mirrored into the own registry are pinned and signed in to as well.
    monkeypatch.setattr(settings, "hub_platform_image_prefix", "registry.example.com/hub/")
    monkeypatch.setattr(settings, "hub_platform_image_tag", versions["meteor-bridge"])
    assert "make up" in _install(client, organization, headers, device).json()["error"]["message"]
    registry.push("hub/hub-tb-gateway", versions["meteor-bridge"], "b")
    assert _install(client, organization, headers, device).status_code == 201
    # The device may pull what it was given.
    images = RegistryImages(db_session, settings, registry)
    assert images._desired_repositories(device, "hub-meteor-bridge") == {"hub/meteor-bridge"}


def test_hub_stacks_are_not_offered_as_updates_or_packages(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    first, second = _device(db_session, organization), _device(db_session, organization, "pi-2")
    assert _install(client, organization, headers, first).status_code == 201
    other = {**SAMPLE, "modbus_host": "10.0.0.9"}
    assert _install(client, organization, headers, second, other).status_code == 201
    software = client.get(f"/api/v1/organizations/{organization.id}/devices/{first.id}/software", headers=headers)
    assert software.status_code == 200, software.text
    assert software.json() and all(item["newer"] is None for item in software.json())
    packages = client.get(f"/api/v1/organizations/{organization.id}/artifacts/packages", headers=headers)
    assert packages.status_code == 200, packages.text
    assert packages.json()["total"] == 0


def test_an_uploaded_stack_named_like_a_hub_app_stays_separate(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    own = Artifact(
        id=uuid.uuid4(),
        organization_id=organization.id,
        name="hub-mosquitto",
        version="1.0",
        kind=ArtifactKind.DOCKER_COMPOSE,
        source=ArtifactSource.FILE,
        spec={"project_name": "own"},
        file_name="compose.yaml",
        storage_key="own/compose.yaml",
        size_bytes=1,
        checksum_sha256="0" * 64,
    )
    db_session.add(own)
    db_session.commit()
    assert _install(client, organization, headers, _device(db_session, organization)).status_code == 201
    hub = db_session.scalar(select(Artifact).where(Artifact.hub_app == "mosquitto"))
    row = db_session.scalar(select(DeviceSoftware).where(DeviceSoftware.workload_key == "hub-mosquitto"))
    row.installed_deployment_id = row.desired_deployment_id
    db_session.commit()

    assert ArtifactRepository(db_session).newest_version(own, device_type_id=None).id == own.id
    artifacts = f"/api/v1/organizations/{organization.id}/artifacts"
    (package,) = client.get(f"{artifacts}/packages", headers=headers).json()["items"]
    assert (package["version_count"], package["device_count"]) == (1, 0)
    assert client.get(f"{artifacts}/{own.id}/devices", headers=headers).json() == []
    assert len(client.get(f"{artifacts}/{hub.id}/devices", headers=headers).json()) == 1
    # The count the console shows is the count that is deleted; MeteorHub's stack stays.
    hub_id = hub.id
    gone = client.delete(
        f"{artifacts}/{own.id}", headers=headers, params={"all_versions": True, "expected_count": 1}
    )
    assert gone.status_code == 204, gone.text
    db_session.expire_all()
    assert db_session.get(Artifact, hub_id) is not None


def test_a_storage_failure_leaves_nothing_behind(
    client: TestClient,
    db_session: Session,
    org,
    object_storage: InMemoryObjectStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    put = object_storage.put

    def fail_second(key, data, *, content_type=None) -> None:
        object_storage.fail_puts = bool(object_storage.objects)
        put(key, data, content_type=content_type)

    monkeypatch.setattr(object_storage, "put", fail_second)
    response = _install(client, organization, headers, device)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "storage_unavailable")
    assert object_storage.objects == {}
    db_session.rollback()  # as the end of a request does
    assert db_session.scalars(select(Artifact)).all() == []


def test_preview_names_the_version_that_runs(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    device = _device(db_session, organization)

    def shown() -> str | None:
        response = client.post(
            _url(organization, "/apps/thingsboard-gateway/preview"),
            headers=headers,
            json={"device_ids": [str(device.id)]},
        )
        return response.json()["devices"][0]["installed_version"]

    assert _install(client, organization, headers, device).status_code == 201
    assert shown() is None  # ordered, not installed yet
    key = catalog()["thingsboard-gateway"].project_name
    row = db_session.scalar(select(DeviceSoftware).where(DeviceSoftware.workload_key == key))
    row.installed_deployment_id = row.desired_deployment_id
    db_session.commit()
    assert shown() == catalog()["thingsboard-gateway"].version


def test_permissions_and_scope(client: TestClient, db_session: Session, org) -> None:
    organization, _ = org
    device = _device(db_session, organization)
    results = {}
    for role in (OrganizationRole.VIEWER, OrganizationRole.OPERATOR):
        email = f"{role.value}@example.com"
        add_member(db_session, organization, create_user(db_session, email=email), role)
        member = auth_header(client, email)
        assert client.get(_url(organization, "/apps"), headers=member).status_code == 200
        results[role.value] = _install(client, organization, member, device).status_code
    assert results == {"viewer": 403, "operator": 201}
    stranger = create_user(db_session, email="stranger@example.com")
    create_org_with_owner(db_session, stranger, slug="other")
    outsider = auth_header(client, "stranger@example.com")
    assert client.get(_url(organization, "/apps"), headers=outsider).status_code == 404
    assert _install(client, organization, outsider, device).status_code == 404
