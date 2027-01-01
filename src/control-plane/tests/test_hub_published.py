# ruff: noqa: F811  (pytest fixtures imported from test_hub_api)
"""Show in MeteorHub: the shipped apps as artifacts, and artifacts that platform admins publish."""

from __future__ import annotations

import base64
import hashlib
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy import text as sql_text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.artifacts.app_page import AppPage
from app.artifacts.image_check import ImageFacts
from app.artifacts.image_digest import DigestResolutionError
from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import HUB_SHIPPED, Artifact
from app.artifacts.service import ArtifactService
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.deployments.service import DeploymentService
from app.devices.models import DeviceType
from app.hub import home as hub_home_module
from app.hub.archive import check_files, pack, read_archive
from app.hub.catalog import CATALOG_DIR, CatalogError, app_folder, catalog
from app.hub.home import ensure_home, hub_home, is_built_in, kept_for_hub, sync_shipped_apps
from app.hub.models import HubPublishedApp
from app.hub.published import check_upload
from app.hub.publishing import HubPublishing
from app.hub.router import get_publishing
from app.identity.models import User
from app.registry.models import RegistryNamespace
from app.tenancy.models import Organization, OrganizationMembership, OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user
from tests.storage import InMemoryObjectStorage
from tests.test_hub_api import _device, _install, _url, devices_finish, org, platform_tag  # noqa: F401
from tests.test_registry_catalog import FakeRegistry

URL = "/api/v1/platform/hub/artifacts"
PASSWORD = {"web_password": "correct-horse-battery"}
DIGEST = "sha256:" + "ab" * 32
PI = {"builtin": "raspberry-pi-4"}
LISTING = {"category": "tools", "license": "MIT", "homepage": "https://example.com"}


def _unreachable(image: str) -> str:
    raise DigestResolutionError("Registry unreachable.")


def _answers(images: list[str]) -> dict[str, ImageFacts]:
    return {image: ImageFacts("ok", architectures=["amd64", "arm64"]) for image in images}


@pytest.fixture(autouse=True)
def registries(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks a real registry: every image is there for two CPUs, and no tag can be looked up."""
    monkeypatch.setattr("app.hub.publishing.resolve_image_digest", _unreachable)
    monkeypatch.setattr("app.hub.publishing.check_images", _answers)
    monkeypatch.setattr(get_settings(), "release_resolve_image_digests", True)


@pytest.fixture
def admin(client: TestClient, db_session: Session) -> dict[str, str]:
    user = create_user(db_session, email="root@example.com")
    user.is_superuser = True
    db_session.commit()
    return auth_header(client, "root@example.com")


@pytest.fixture
def home(db_session: Session, object_storage: InMemoryObjectStorage, admin) -> Organization:
    assert sync_shipped_apps(db_session, object_storage, get_settings()) is True
    organization = hub_home(db_session)
    assert organization is not None
    return organization


def _named(db: Session, home: Organization, name: str) -> Artifact:
    query = select(Artifact).where(Artifact.organization_id == home.id, Artifact.name == name)
    found = db.scalar(query.order_by(Artifact.created_at.desc()).limit(1))
    assert found is not None
    return found


def _save(client: TestClient, organization: Organization, headers, version: str = "1.0", **changes: Any) -> str:
    """An app somebody makes in the form; returns the id of its artifact."""
    body: dict[str, Any] = {
        "name": "Door counter",
        "version": version,
        "services": [
            {"name": "web", "image": "nginx:1.29", "image_digest": DIGEST, "ports": ["8088:80"]},
        ],
        "page": {"summary": "Counts people at the door.", "readme": "# Door counter", "web": {"port": 80}},
        **changes,
    }
    response = client.post(f"/api/v1/organizations/{organization.id}/artifacts/stacks", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()["artifact"]["id"]


def _tick(client: TestClient, headers, artifact_id: Any, **changes: Any):
    return client.put(f"{URL}/{artifact_id}", headers=headers, json={**LISTING, **changes})


def _code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def _hub(client: TestClient, organization, headers) -> dict[str, dict]:
    return {app["slug"]: app for app in client.get(_url(organization, "/apps"), headers=headers).json()}


# ---------------------------------------------------------------- the hub's organization
def test_the_shipped_apps_are_artifacts_of_meteor_edge(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage, home: Organization, admin
) -> None:
    assert (home.name, home.slug) == ("meteor-edge", "meteor-edge")
    rows = {row.slug: row for row in db_session.scalars(select(HubPublishedApp))}
    assert set(rows) == set(catalog())
    for slug, app in catalog().items():
        artifact = db_session.get(Artifact, rows[slug].artifact_id)
        assert (artifact.name, artifact.version) == (app.title, app.version)
        shown = client.get(f"{URL}/{artifact.id}", headers=admin).json()
        assert (shown["shown"], shown["helper"], shown["problems"]) == (True, app.hidden, []), shown
    # Once: a restart adds nothing.
    count = db_session.scalar(select(func.count()).select_from(Artifact))
    assert sync_shipped_apps(db_session, object_storage, get_settings()) is True
    assert db_session.scalar(select(func.count()).select_from(Artifact)) == count
    refused = client.delete(f"/api/v1/organizations/{home.id}", headers=admin)
    assert _code(refused)[1] == "organization_is_hub_home", refused.text


def test_no_organization_without_a_platform_admin(db_session: Session, object_storage: InMemoryObjectStorage) -> None:
    create_user(db_session, email="owner@example.com")
    assert sync_shipped_apps(db_session, object_storage, get_settings()) is False
    assert db_session.scalar(select(Organization)) is None


@pytest.mark.parametrize("by_admin", [True, False])
def test_a_customers_meteor_edge_is_never_taken_over(db_session: Session, admin, by_admin: bool) -> None:
    root = db_session.scalar(select(User).where(User.email == "root@example.com"))
    owner = root if by_admin else create_user(db_session, email="customer@example.com")
    theirs, _ = create_org_with_owner(db_session, owner, slug="meteor-edge")
    if not by_admin:
        add_member(db_session, theirs, root, OrganizationRole.VIEWER)
    made = ensure_home(db_session)
    db_session.commit()
    assert (made.id == theirs.id) is by_admin
    assert made.slug == ("meteor-edge" if by_admin else "meteor-edge-2")
    owners = select(OrganizationMembership.user_id).where(OrganizationMembership.organization_id == made.id)
    assert list(db_session.scalars(owners)) == [root.id]


def test_an_upgrade_adds_the_newer_version(
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    home: Organization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = db_session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == "uptime-kuma"))
    before = row.artifact_id
    row.listed = False
    db_session.commit()
    newer = {**catalog(), "uptime-kuma": catalog()["uptime-kuma"].model_copy(update={"version": "9.0.0-1"})}
    monkeypatch.setattr("app.hub.home.catalog", lambda: newer)
    sync_shipped_apps(db_session, object_storage, get_settings())
    db_session.refresh(row)
    assert (row.version, row.shipped_version) == ("9.0.0-1", "9.0.0-1") and row.artifact_id != before
    assert row.listed is False  # an unticked app stays unticked
    assert db_session.get(Artifact, before) is not None


# ---------------------------------------------------------------- an app of one's own
def test_an_artifact_is_offered_installed_and_taken_back(
    client: TestClient, db_session: Session, org, home: Organization, admin
) -> None:
    organization, headers = org
    artifact_id = _save(client, home, admin)
    shown = client.get(f"{URL}/{artifact_id}", headers=admin).json()
    assert (shown["shown"], shown["problems"], shown["copies"], shown["has_web"]) == (False, [], False, True)
    assert "tools" in shown["categories"] and "door-counter" not in _hub(client, organization, headers)

    ticked = _tick(client, admin, artifact_id, web_login=True)
    assert ticked.status_code == 200, ticked.text
    assert ticked.json()["shown"] is True and ticked.json()["offered_version"] == "1.0-1"
    app = _hub(client, organization, headers)["door-counter"]
    assert (app["title"], app["version"], app["published"]) == ("Door counter", "1.0-1", True)
    device = _device(db_session, organization)
    installed = _install(client, organization, headers, device, {}, slug="door-counter")
    assert installed.status_code == 201, installed.text

    # The README is read from the app page: a correction shows at once.
    page = {"summary": "Counts people at the door.", "readme": "# New words", "web": {"port": 80}}
    base = f"/api/v1/organizations/{home.id}/artifacts"
    assert client.put(f"{base}/{artifact_id}/page", headers=admin, json=page).status_code == 200
    detail = client.get(_url(organization, "/apps/door-counter"), headers=headers).json()
    assert detail["readme"] == "# New words"

    # Shown: it cannot be deleted. A newer version waits until it is ticked.
    assert _code(client.delete(f"{base}/{artifact_id}", headers=admin)) == (409, "artifact_in_hub")
    second = _save(client, home, admin, "1.1")
    waiting = client.get(f"{URL}/{second}", headers=admin).json()
    assert (waiting["shown"], waiting["offered_version"], waiting["category"]) == (False, "1.0-1", "tools")
    pruned = client.post(f"{base}/{second}/prune", headers=admin, json={"keep": 1}).json()
    assert [(kept["version"], kept["reason"]) for kept in pruned["kept"]] == [("1.0", "in_hub")]
    assert _tick(client, admin, second).json()["offered_version"] == "1.1-1"
    assert _code(_tick(client, admin, artifact_id)) == (422, "hub_app_invalid")  # older

    # Unticked: no new installs, but the device that has the app keeps its settings.
    # Also from the page of another version of the app.
    gone = client.delete(f"{URL}/{artifact_id}", headers=admin).json()
    assert (gone["shown"], gone["offered_version"]) == (False, None)
    again = client.get(f"{URL}/{second}", headers=admin).json()
    assert (again["shown"], again["category"], again["problems"]) == (False, "tools", [])
    assert "door-counter" not in _hub(client, organization, headers)
    other = _device(db_session, organization, "pi-2")
    assert _code(_install(client, organization, headers, other, {}, slug="door-counter")) == (422, "hub_app_unlisted")
    again = _install(client, organization, headers, device, {}, slug="door-counter")
    assert again.status_code == 201, again.text
    assert _tick(client, admin, second).json()["shown"] is True
    actions = db_session.scalars(
        select(AuditEvent.action).where(AuditEvent.resource_type == "hub_app").order_by(AuditEvent.created_at)
    )
    assert list(actions) == ["hub_app.publish", "hub_app.publish", "hub_app.unlist", "hub_app.publish"]


def test_only_platform_admins_decide(client: TestClient, db_session: Session, org, home: Organization, admin) -> None:
    organization, headers = org
    member = create_user(db_session, email="maker@example.com")
    add_member(db_session, home, member, OrganizationRole.ADMIN)
    maker = auth_header(client, "maker@example.com")
    prepared = _save(client, home, maker)
    for call in (client.get(f"{URL}/{prepared}", headers=maker), _tick(client, maker, prepared)):
        assert _code(call) == (403, "platform_admin_required")
    # Not a real member of the customer's organization: its apps stay private.
    theirs = _save(client, organization, headers)
    assert _code(_tick(client, admin, theirs)) == (403, "hub_not_a_member")
    assert _tick(client, admin, prepared).status_code == 200
    # Every organization reads its page now: members of meteor-edge no longer change it.
    page = f"/api/v1/organizations/{home.id}/artifacts/{prepared}/page"
    words = {"summary": "Something else entirely.", "readme": "# Bad"}
    assert _code(client.put(page, headers=maker, json=words)) == (403, "platform_admin_required")
    assert client.put(page, headers=admin, json=words).status_code == 200


def test_apps_from_before_become_artifacts(
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    home: Organization,
    client: TestClient,
    admin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uploads of the earlier publish page, unlisted ones too; one that does not fit stops no other."""
    artifact_id = _save(client, home, admin)
    assert _tick(client, admin, artifact_id).status_code == 200
    row = _row(db_session, "door-counter")
    files = read_archive(row.archive)
    # Older than what MeteorCloud ships by now: kept as an artifact, and the shipped one is offered.
    kuma = _row(db_session, "uptime-kuma")
    old = app_folder("uptime-kuma")
    own = {str(path.relative_to(old)): path.read_bytes() for path in old.rglob("*") if path.is_file()}
    shipped = catalog()["uptime-kuma"].version
    own["app.toml"] = own["app.toml"].replace(shipped.encode(), b"1.0.0-1", 1)
    kuma.archive, kuma.version, kuma.from_upload = pack(own), "1.0.0-1", True
    kuma.checksum_sha256 = hashlib.sha256(kuma.archive).hexdigest()
    kuma.artifact_id = kuma.shipped_version = None
    for slug, readme in (("a-big-one", b"x" * 150_000), ("z-hidden", b"# Hi")):
        text = files["app.toml"].decode().replace('"door-counter"', f'"{slug}"').replace('"Door counter"', f'"{slug}"')
        data = pack({**files, "app.toml": text.encode(), "README.md": readme})
        checksum = hashlib.sha256(data).hexdigest()
        more = {"archive": data, "checksum_sha256": checksum, "listed": False, "from_upload": True}
        db_session.add(HubPublishedApp(slug=slug, title=slug, version=row.version, **more))
    # One that an artifact cannot hold: two containers on one port, of which an install has only one.
    text = files["app.toml"].decode().replace('"door-counter"', '"a-clash"').replace('"Door counter"', '"a-clash"')
    data = pack({**files, "app.toml": text.encode()})
    checksum = hashlib.sha256(data).hexdigest()
    more = {"archive": data, "checksum_sha256": checksum, "from_upload": True}
    db_session.add(HubPublishedApp(slug="a-clash", title="a-clash", version=row.version, **more))
    real = hub_home_module.artifact_spec

    def refuses(settings, parts):
        if "a-clash" in parts.spec["project_name"]:
            raise ValidationAppError("invalid_artifact_spec", "both publish host port 8088")
        return real(settings, parts)

    monkeypatch.setattr(hub_home_module, "artifact_spec", refuses)
    # An older upload of an app that comes with MeteorCloud: the newer one took over.
    _row(db_session, "telegraf").from_upload = True
    db_session.commit()
    sync_shipped_apps(db_session, object_storage, get_settings())
    assert _row(db_session, "telegraf").from_upload is False
    kuma = _row(db_session, "uptime-kuma")
    assert (kuma.version, kuma.archive, kuma.from_upload) == (shipped, None, False)
    versions = db_session.scalars(select(Artifact.version).where(Artifact.name == catalog()["uptime-kuma"].title))
    assert "1.0.0-1" in set(versions)
    assert _row(db_session, "a-big-one").artifact_id is None
    assert _row(db_session, "a-clash").archive is not None and _row(db_session, "a-clash").artifact_id is None
    made = _row(db_session, "z-hidden")
    assert made.artifact_id is not None and made.listed is False
    assert _tick(client, admin, made.artifact_id).json()["shown"] is True
    # Never made an artifact twice, also when somebody deletes it.
    count = select(func.count()).select_from(Artifact)
    before = db_session.scalar(count)
    sync_shipped_apps(db_session, object_storage, get_settings())
    assert db_session.scalar(count) == before


def test_an_own_app_of_the_same_name_stays_its_own(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage, admin
) -> None:
    root = db_session.scalar(select(User).where(User.email == "root@example.com"))
    theirs, _ = create_org_with_owner(db_session, root, slug="meteor-edge")
    _save(client, theirs, admin, name="Telegraf")
    sync_shipped_apps(db_session, object_storage, get_settings())
    assert db_session.get(Artifact, _row(db_session, "telegraf").artifact_id).name == "Telegraf (MeteorHub)"
    again = _save(client, theirs, admin, "1.1", name="Telegraf")
    assert "hub_slug" not in db_session.get(Artifact, uuid.UUID(again)).metadata_


def test_what_is_missing_is_listed(client: TestClient, home: Organization, admin) -> None:
    service = {
        "name": "web",
        "image": "nginx:1.29",
        "image_digest": DIGEST,
        "environment": {"API_TOKEN": "abc123def", "ZONE": "${ZONE}"},
    }
    artifact_id = _save(client, home, admin, services=[service], page={"web": {"port": 80}})
    problems = client.get(f"{URL}/{artifact_id}", headers=admin).json()["problems"]
    assert problems == ["Add a README.", "Add a summary of at least 10 characters."]
    refused = _tick(client, admin, artifact_id, category="", license="")
    assert _code(refused) == (422, "hub_app_invalid")
    message = refused.json()["error"]["message"]
    for part in ("README", "summary", "category", "license", "API_TOKEN looks", "${ZONE}", "Publish port 80"):
        assert part in message


def test_images_must_be_there_for_everyone(
    client: TestClient, home: Organization, admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact_id = _save(client, home, admin)
    monkeypatch.setattr(
        "app.hub.publishing.check_images", lambda images: {i: ImageFacts("missing", "Not public.") for i in images}
    )
    refused = _tick(client, admin, artifact_id)
    assert "cannot be downloaded by every device. Not public." in refused.json()["error"]["message"]


def test_the_bus_helpers_cannot_be_unticked(client: TestClient, db_session: Session, home, admin) -> None:
    broker = _named(db_session, home, catalog()["mosquitto"].title)
    assert _code(client.delete(f"{URL}/{broker.id}", headers=admin)) == (422, "hub_app_helper")
    assert _code(_tick(client, admin, broker.id)) == (422, "hub_app_helper")


def test_a_shipped_app_gets_a_version_of_ones_own_and_goes_back(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage, org, home: Organization, admin
) -> None:
    organization, headers = org
    shipped = _named(db_session, home, catalog()["zigbee2mqtt"].title)
    base = f"/api/v1/organizations/{home.id}/artifacts"
    listing = client.get(f"{URL}/{shipped.id}", headers=admin).json()
    assert listing["special_parts"] and listing["built_in"] is True
    services = shipped.spec["services"]
    services[0]["environment"] = {**services[0]["environment"], "EXTRA": "1"}
    changes = {
        "name": shipped.name,
        "services": services,
        "files": [{"path": entry["path"], "keep": True} for entry in shipped.spec.get("files") or []],
        "files_from": str(shipped.id),
        "secret_env": shipped.spec.get("secret_env") or [],
        "page": client.get(f"{base}/{shipped.id}/page", headers=admin).json(),
    }
    own = _save(client, home, admin, "99.0", **changes)
    names = ("category", "license", "license_text", "homepage", "web_login")
    ticked = _tick(client, admin, own, **{name: listing[name] for name in names})
    assert ticked.status_code == 200, ticked.text
    assert ticked.json()["special_parts"] == listing["special_parts"]
    assert _hub(client, organization, headers)["zigbee2mqtt"]["version"] == "99.0-1"
    # An upgrade with an older version changes nothing; a Deploy past the hub is refused.
    sync_shipped_apps(db_session, object_storage, get_settings())
    assert _hub(client, organization, headers)["zigbee2mqtt"]["version"] == "99.0-1"
    device = _device(db_session, home)
    body = {"artifact_id": own, "target": {"device_ids": [str(device.id)]}}
    direct = client.post(f"/api/v1/organizations/{home.id}/deployments", headers=admin, json=body)
    assert _code(direct) == (422, "install_from_hub")
    # The way back cannot be deleted.
    assert _code(client.delete(f"{base}/{shipped.id}", headers=admin)) == (409, "artifact_in_hub")
    # Back to the one that comes with MeteorCloud.
    back = _tick(client, admin, shipped.id)
    assert back.status_code == 200 and back.json()["shown"] is True, back.text
    app = _hub(client, organization, headers)["zigbee2mqtt"]
    assert (app["version"], app["published"]) == (catalog()["zigbee2mqtt"].version, False)


def test_a_single_container_is_an_app_too(client: TestClient, db_session: Session, org, home, admin) -> None:
    organization, headers = org
    pi = DeviceType(organization_id=home.id, name="Raspberry Pi", slug="pi", metadata_={"builtin": "raspberry-pi-4"})
    own = DeviceType(organization_id=home.id, name="My board", slug="mine", metadata_={})
    db_session.add_all([pi, own])
    db_session.commit()
    base = f"/api/v1/organizations/{home.id}/artifacts"
    body = {
        "image": "nginx:1.29",
        "image_digest": DIGEST,
        "name": "Shop page",
        "version": "1.29",
        "spec": {"container_name": "shop", "ports": ["8088:80"], "env": {"GREETING": "costs $5"}},
        "device_type_ids": [str(own.id)],
        "page": {"summary": "A page for the shop floor.", "readme": "# Shop", "web": {"port": 80}},
    }
    made = client.post(f"{base}/images", headers=admin, json=body)
    assert made.status_code == 201, made.text
    artifact_id = made.json()["id"]
    assert "My board, a device type only" in _tick(client, admin, artifact_id).json()["error"]["message"]
    changed = client.patch(f"{base}/{artifact_id}", headers=admin, json={"device_type_ids": [str(pi.id)]})
    assert changed.status_code == 200, changed.text
    ticked = _tick(client, admin, artifact_id)
    assert ticked.status_code == 200, ticked.text
    # Only for that device type.
    other = _device(db_session, organization)
    refused = _install(client, organization, headers, other, {}, slug="shop-page")
    assert refused.status_code == 422, refused.text
    theirs = DeviceType(organization_id=organization.id, name="Pi", slug="pi", metadata_={"builtin": "raspberry-pi-4"})
    db_session.add(theirs)
    db_session.flush()
    fits = _device(db_session, organization, "pi-4")
    fits.device_type_id = theirs.id
    db_session.commit()
    installed = _install(client, organization, headers, fits, {}, slug="shop-page")
    assert installed.status_code == 201, installed.text


def test_an_image_built_with_meteorcloud_is_not_looked_up(client: TestClient, db_session: Session, home, admin) -> None:
    gateway = _named(db_session, home, catalog()["thingsboard-gateway"].title)
    base = f"/api/v1/organizations/{home.id}/artifacts"
    own = _save(
        client,
        home,
        admin,
        "99.0",
        name=gateway.name,
        services=gateway.spec["services"],
        files=[{"path": entry["path"], "keep": True} for entry in gateway.spec.get("files") or []],
        files_from=str(gateway.id),
        page=client.get(f"{base}/{gateway.id}/page", headers=admin).json(),
    )
    (service,) = db_session.get(Artifact, own).spec["services"]
    assert service["image"].startswith("hub-tb-gateway") and "image_digest" not in service
    ticked = _tick(client, admin, own)
    assert ticked.status_code == 200, ticked.text
    assert "gateway runs an image that is built with MeteorCloud." in ticked.json()["special_parts"]


# ---------------------------------------------------------------- an app of another organization
def test_an_app_of_another_organization_is_copied_with_its_images(
    client: TestClient, db_session: Session, object_storage, org, home: Organization, monkeypatch
) -> None:
    organization, headers = org
    root = db_session.scalar(select(User).where(User.email == "root@example.com"))
    add_member(db_session, organization, root, OrganizationRole.VIEWER)
    admin = auth_header(client, "root@example.com")
    registry = FakeRegistry()
    registry.push("acme/counter", "1.0")
    digest = registry.images["acme/counter"]["1.0"]
    monkeypatch.setattr(get_settings(), "registry_provider", "distribution")
    monkeypatch.setattr(get_settings(), "registry_public_host", "registry.example.com")

    def publishing() -> HubPublishing:
        service = HubPublishing(db_session, object_storage, get_settings())
        service.registry = registry
        return service

    client.app.dependency_overrides[get_publishing] = publishing
    db_session.add(RegistryNamespace(name="acme", organization_id=organization.id))
    artifact = Artifact(
        organization_id=organization.id,
        name="Door counter",
        version="1.0",
        kind=ArtifactKind.DOCKER,
        source=ArtifactSource.REGISTRY_IMAGE,
        image_ref="registry.example.com/acme/counter:1.0",
        image_digest=digest,
        size_bytes=0,
        spec={"container_name": "counter", "ports": ["8088:80"]},
        platforms=[],
        metadata_={},
        app_page={"summary": "Counts people at the door.", "readme": "# Door counter"},
        device_types=[DeviceType(organization_id=organization.id, name="Pi", slug="pi", metadata_=PI)],
    )
    db_session.add(artifact)
    db_session.commit()

    assert client.get(f"{URL}/{artifact.id}", headers=admin).json()["copies"] is True
    ticked = _tick(client, admin, artifact.id)
    assert ticked.status_code == 200, ticked.text
    assert ticked.json()["shown"] is True
    copy = db_session.get(Artifact, _row(db_session, "door-counter").artifact_id)
    assert (copy.organization_id, copy.version) == (home.id, "1.0")
    (service,) = copy.spec["services"]
    assert service["image"].startswith("registry.example.com/hub/door-counter/counter:1.0-")
    assert service["image_digest"] == digest and digest in registry.images["hub/door-counter/counter"].values()
    assert [t.metadata_["builtin"] for t in copy.device_types] == ["raspberry-pi-4"]
    # Ticked again for another category: still one copy.
    assert _tick(client, admin, artifact.id, category="network").json()["category"] == "network"
    copies = select(func.count()).select_from(Artifact).where(
        Artifact.organization_id == home.id, Artifact.name == "Door counter"
    )
    assert db_session.scalar(copies) == 1
    # New words on its page reach the hub; what would change the containers needs a new version.
    artifact.app_page = {**artifact.app_page, "summary": "Counts everybody at the door."}
    db_session.commit()
    assert _tick(client, admin, artifact.id).status_code == 200
    db_session.refresh(copy)
    assert copy.app_page["summary"] == "Counts everybody at the door."
    words = artifact.app_page
    artifact.app_page = {**words, "settings": [{"name": "ZONE", "label": "Zone", "type": "text"}]}
    db_session.commit()
    assert _code(_tick(client, admin, artifact.id)) == (409, "hub_app_changed")
    db_session.refresh(copy)
    assert copy.app_page["summary"] == "Counts everybody at the door." and not copy.app_page.get("settings")
    artifact.app_page = words
    db_session.commit()
    # A version made from the copy takes over: the first one no longer counts as shown.
    newer = client.post(
        f"/api/v1/organizations/{home.id}/artifacts/{copy.id}/versions", headers=admin, json={"version": "1.0.1"}
    )
    assert client.get(f"{URL}/{newer.json()['id']}", headers=admin).json()["problems"] == []
    assert _tick(client, admin, newer.json()["id"]).json()["offered_version"] == "1.0.1-1"
    assert client.get(f"{URL}/{artifact.id}", headers=admin).json()["shown"] is False
    # The name is theirs now, also in the hub's own organization.
    clash = _save(client, home, admin, "5.0", name="Door-counter")
    assert _code(_tick(client, admin, clash)) == (409, "hub_app_exists")


def _row(db: Session, slug: str) -> HubPublishedApp:
    row = db.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == slug))
    assert row is not None
    return row


def test_unticked_while_an_install_runs(
    client: TestClient, db_session: Session, org, home: Organization, admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deploying the broker first commits: what a platform admin did by then counts."""
    organization, headers = org
    row = _row(db_session, "node-red")
    device = _device(db_session, organization)
    deploy = DeploymentService.create_deployment

    def unticked_meanwhile(self, **kwargs):
        result = deploy(self, **kwargs)
        row.listed = False
        db_session.commit()
        return result

    monkeypatch.setattr(DeploymentService, "create_deployment", unticked_meanwhile)
    refused = _install(client, organization, headers, device, PASSWORD, slug="node-red")
    assert _code(refused) == (422, "hub_app_unlisted"), refused.text


# ---------------------------------------------------------------- the checks of the app folder
def _folder(tmp_path: Path, source: str, slug: str, *changes: tuple[str, str]) -> Callable[[], dict[str, bytes]]:
    folder = tmp_path / slug
    shutil.copytree(CATALOG_DIR / source, folder, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = folder / "app.toml"
    text = manifest.read_text().replace(f'slug = "{source}"', f'slug = "{slug}"')
    for old, new in changes:
        assert old in text
        text = text.replace(old, new)
    manifest.write_text(text)
    return lambda: {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("source", "slug", "changes", "problems"),
    [
        ("mosquitto", "mosquitto", [], ["need it as it is"]),
        ("meteor-bridge", "my-bridge", [], ["built with MeteorCloud", "hidden", "identity", "platform values"]),
        ("node-red", "my-flows", [], ["local bus user nodered is also node-red's"]),
        ("uptime-kuma", "my-monitor", [("requires = { ", 'requires = { apps = ["node-red"], ')], ["can only require"]),
        ("uptime-kuma", "my-monitor", [('file = "LICENSE.md"', 'file = "/proc/self/environ"')], ["not a file"]),
    ],
)
def test_an_app_cannot_break_the_hub(tmp_path: Path, source, slug, changes, problems) -> None:
    files = _folder(tmp_path / "in", source, slug, *changes)()
    with pytest.raises(CatalogError) as caught:
        check_upload(check_files(files), {}, tmp_path / "out")
    for text in problems:
        assert text in str(caught.value)


def test_only_the_version_shipped_now_is_kept(db_session: Session, home: Organization) -> None:
    artifact = _named(db_session, home, catalog()["uptime-kuma"].title)
    assert is_built_in(artifact, "uptime-kuma")
    # Another app ships this number, this one no longer does.
    other = next(app.version for slug, app in catalog().items() if app.version != catalog()["uptime-kuma"].version)
    _row(db_session, "uptime-kuma").listed = False
    artifact.metadata_ = {**artifact.metadata_, HUB_SHIPPED: other}
    db_session.flush()
    assert kept_for_hub(db_session, [artifact]) == set()


@pytest.mark.parametrize("call", ["page", "delete", "delete all", "prune"])
def test_changes_wait_for_a_publish(client: TestClient, db_session: Session, home, admin, engine, call: str) -> None:
    """Show in MeteorHub and a change of the same version: the second one sees what the first did."""
    member = create_user(db_session, email="maker@example.com")
    add_member(db_session, home, member, OrganizationRole.ADMIN)
    artifact_id = uuid.UUID(_save(client, home, admin))
    _save(client, home, admin, "2.0")
    artifacts = ArtifactService(db_session, InMemoryObjectStorage(), settings=get_settings())
    given = {"actor": member, "organization_id": home.id, "artifact_id": artifact_id}
    calls = {
        "page": lambda: artifacts.set_page(**given, page=AppPage(summary="Something else.")),
        "delete": lambda: artifacts.delete_artifact(**given),
        "delete all": lambda: artifacts.delete_all_versions(**given),
        "prune": lambda: artifacts.prune_versions(**given, keep=1, dry_run=False),
    }
    with engine.connect() as publishing:
        publishing.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("hub-publish", 0))))
        db_session.execute(sql_text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(OperationalError, match="lock timeout"):
            calls[call]()
        db_session.rollback()


def test_a_stored_app_is_read_back(client: TestClient, db_session: Session, home: Organization, admin) -> None:
    text = base64.b64encode(b"hello").decode()
    service = {
        "name": "web",
        "image": "nginx:1.29",
        "image_digest": DIGEST,
        "files": ["./hello.txt:/usr/share/nginx/html/hello.txt:ro"],
    }
    page = {"summary": "Says hello to everyone.", "readme": "# Hello"}
    artifact_id = _save(
        client, home, admin, services=[service], page=page, files=[{"path": "hello.txt", "content_base64": text}]
    )
    ticked = _tick(client, admin, artifact_id, license_text="Do what you want.")
    assert ticked.status_code == 200, ticked.text
    files = read_archive(_row(db_session, "door-counter").archive)
    assert files["files/hello.txt"] == b"hello" and files["LICENSE.md"] == b"Do what you want.\n"


def test_a_missing_device_type_stops_no_other_app(
    db_session: Session, object_storage: InMemoryObjectStorage, admin, monkeypatch
) -> None:
    """The app is not offered to every device instead, and the other apps are still added."""
    apps = {slug: app.model_copy() for slug, app in catalog().items()}
    first = next(iter(apps))
    apps[first].device_types = ["no-such-board"]
    monkeypatch.setattr("app.hub.home.catalog", lambda: apps)
    assert sync_shipped_apps(db_session, object_storage, get_settings())
    slugs = set(db_session.scalars(select(HubPublishedApp.slug)))
    assert slugs == set(apps) - {first}
