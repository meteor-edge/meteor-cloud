"""The MeteorHub namespace: platform admins push, every organization and its devices pull."""

from __future__ import annotations

import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.deployments.kinds import WorkloadKind
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware
from app.identity.models import User
from app.registry import images as registry_images
from app.registry.access import sign_platform_push_grant
from app.registry.images import RegistryImages
from app.registry.models import RegistryNamespace
from app.tenancy.models import Organization
from tests.conftest import create_org_with_owner, create_user
from tests.test_registry import HOST, _access, _login, _setup, _token, registry, registry_settings  # noqa: F401
from tests.test_registry_catalog import FakeRegistry
from tests.test_registry_device_pull import _device


def _make_admin(db: Session, email: str) -> None:
    user = db.scalar(select(User).where(User.email == email))
    user.is_superuser = True
    db.commit()


def test_platform_admin_pushes_to_hub_and_everyone_pulls(registry: TestClient, db_session: Session) -> None:  # noqa: F811
    own, own_headers = _setup(registry, db_session, slug="ops", email="root@example.com")
    _make_admin(db_session, "root@example.com")
    customer, customer_headers = _setup(registry, db_session, slug="customer", email="owner@example.com")

    admin_push = _token(registry, own, own_headers)["token"]
    assert _access(registry, db_session, admin_push, "repository:hub/gateway:pull,push") == {
        "hub/gateway": ["pull", "push"]
    }
    # A customer's tokens pull hub images, never push them; robots neither.
    customer_push = _token(registry, customer, customer_headers)["token"]
    assert _access(registry, db_session, customer_push, "repository:hub/gateway:pull,push,delete") == {
        "hub/gateway": ["pull"]
    }
    robot = _token(registry, customer, customer_headers, kind="robot", access="push")["token"]
    assert _access(registry, db_session, robot, "repository:hub/gateway:pull,push") == {"hub/gateway": ["pull"]}
    # The admin's own pull token pulls only.
    admin_pull = _token(registry, own, own_headers, access="pull")["token"]
    assert _access(registry, db_session, admin_pull, "repository:hub/gateway:pull,push") == {"hub/gateway": ["pull"]}


def test_no_organization_gets_the_hub_namespace(registry: TestClient, db_session: Session) -> None:  # noqa: F811
    org, headers = _setup(registry, db_session, slug="hub", email="hub@example.com")
    info = registry.get(f"/api/v1/organizations/{org.id}/registry", headers=headers).json()
    assert info["namespace"] == "hub-2"
    assert db_session.get(RegistryNamespace, "hub") is None


def test_an_organization_that_already_owns_hub_keeps_it(registry: TestClient, db_session: Session) -> None:  # noqa: F811
    # Before the name was reserved: the hub stays off rather than mixing their images with it.
    owner = create_user(db_session, email="early@example.com")
    early, _ = create_org_with_owner(db_session, owner, slug="early")
    db_session.add(RegistryNamespace(name="hub", organization_id=early.id))
    db_session.commit()
    org, headers = _setup(registry, db_session, slug="ops", email="root@example.com")
    _make_admin(db_session, "root@example.com")
    secret = _token(registry, org, headers)["token"]
    assert _access(registry, db_session, secret, "repository:hub/gateway:pull,push") == {}


@pytest.fixture
def fake(registry: TestClient, monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:  # noqa: F811
    value = FakeRegistry()
    monkeypatch.setattr(registry_images, "registry_client", lambda session, settings: value)
    return value


def test_hub_images_deploy_and_devices_pull_them(registry: TestClient, db_session: Session, fake: FakeRegistry) -> None:  # noqa: F811
    org, headers = _setup(registry, db_session)
    registry.get(f"/api/v1/organizations/{org.id}/registry", headers=headers)  # claims the namespace
    fake.push("hub/gateway", "1.0")
    images = RegistryImages(db_session, registry_settings(), fake)
    pinned = images.pin_all(org.id, {"registry_images": [f"{HOST}/hub/gateway:1.0"]}, None)
    [entry] = pinned["registry_images"]
    assert entry.startswith(f"{HOST}/hub/gateway:1.0@sha256:")

    device_id, device_headers = _device(registry, org, headers)
    artifact = Artifact(
        organization_id=org.id, name="gw", version="1", kind=ArtifactKind.DOCKER_COMPOSE,
        source=ArtifactSource.FILE, storage_key="test/gw", checksum_sha256="0" * 64, size_bytes=1,
        file_name="compose.yaml", content_type="application/yaml",
    )  # fmt: skip
    db_session.add(artifact)
    db_session.flush()
    deployment = Deployment(
        organization_id=org.id, artifact_id=artifact.id, kind=WorkloadKind.DOCKER_COMPOSE.value,
        workload_key="gw", spec=pinned, target={}, rollout={}, status="completed", provider="native",
    )  # fmt: skip
    db_session.add(deployment)
    db_session.flush()
    db_session.add(
        DeviceSoftware(
            organization_id=org.id, device_id=uuid.UUID(device_id), workload_key="gw", kind="docker_compose",
            desired_deployment_id=deployment.id, desired_spec=pinned,
        )
    )  # fmt: skip
    db_session.flush()
    issued = registry.post("/api/v1/agent/registry/pull-token", headers=device_headers, json={"workload_key": "gw"})
    assert issued.status_code == 200, issued.text
    found = RegistryImages(db_session, registry_settings(), fake).pullable_repositories(issued.json()["password"])
    assert found is not None and found[1] == {"hub/gateway"}
    assert db_session.get(Organization, org.id) is not None


def test_hub_access_stays_within_the_role(registry: TestClient, db_session: Session) -> None:  # noqa: F811
    from app.authorization.models import Role
    from app.tenancy.models import OrganizationMembership

    org, headers = _setup(registry, db_session, slug="ops", email="root@example.com")
    _make_admin(db_session, "root@example.com")
    secret = _token(registry, org, headers)["token"]
    # Their membership drops to a role without image.push: the older push token pushes no more.
    membership = db_session.scalar(
        select(OrganizationMembership).where(OrganizationMembership.organization_id == org.id)
    )
    membership.role_id = db_session.scalar(select(Role.id).where(Role.key == "viewer", Role.organization_id.is_(None)))
    db_session.commit()
    assert _access(registry, db_session, secret, "repository:hub/gateway:pull,push,delete") == {"hub/gateway": ["pull"]}


def test_hub_pushes_are_audited(registry: TestClient, db_session: Session) -> None:  # noqa: F811
    from app.audit.models import AuditEvent
    from app.registry.catalog import CatalogService
    from app.registry.models import RegistryToken

    org, headers = _setup(registry, db_session, slug="ops", email="root@example.com")
    _make_admin(db_session, "root@example.com")
    token_id = _token(registry, org, headers)["id"]
    CatalogService(db_session, registry_settings(), FakeRegistry()).handle_events(
        [{"action": "push", "target": {"repository": "hub/gateway", "tag": "1.0", "digest": "sha256:" + "a" * 64},
          "actor": {"name": token_id}}]
    )  # fmt: skip
    row = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "hub_image.push"))
    assert row is not None and row.organization_id == org.id and row.actor_id == token_id
    assert row.metadata_["repository"] == "hub/gateway"
    assert db_session.get(RegistryToken, uuid.UUID(token_id)) is not None


def test_hub_images_are_kept_while_any_organization_uses_them(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,
) -> None:
    from app.registry.catalog import CatalogService, pin_tag

    org, headers = _setup(registry, db_session)
    registry.get(f"/api/v1/organizations/{org.id}/registry", headers=headers)
    fake.push("hub/gateway", "1.0")
    images = RegistryImages(db_session, registry_settings(), fake)
    pinned = images.pin_all(org.id, {"registry_images": [f"{HOST}/hub/gateway:1.0"]}, None)
    old = pin_tag("sha256:" + "a" * 64)
    assert set(fake.images["hub/gateway"]) == {"1.0", old}

    artifact = Artifact(
        organization_id=org.id, name="gw", version="1", kind=ArtifactKind.DOCKER_COMPOSE,
        source=ArtifactSource.FILE, storage_key="test/gw", checksum_sha256="0" * 64, size_bytes=1,
        file_name="compose.yaml", content_type="application/yaml", spec=pinned,
    )  # fmt: skip
    db_session.add(artifact)
    db_session.commit()
    # Entries nobody checked must not reach the registry.
    artifact.spec = {"registry_images": [*pinned["registry_images"], f"{HOST}/hub/gateway:1.0@x y"]}
    db_session.commit()
    fake.push("hub/gateway", "1.0", "b")  # the tag moves
    fake.images["hub/gateway"].pop(old)  # and the pin is lost
    fake.images["hub/gateway"]["sha256:" + "a" * 64] = "sha256:" + "a" * 64  # the content is still there
    catalog = CatalogService(db_session, registry_settings(), fake)
    asked: list[str] = []
    digest = fake.digest
    fake.digest = lambda repository, reference: asked.append(reference) or digest(repository, reference)
    assert catalog.reconcile() == 1
    assert "x y" not in asked
    assert fake.images["hub/gateway"][old] == "sha256:" + "a" * 64

    db_session.delete(artifact)
    db_session.commit()
    catalog.reconcile()
    assert old not in fake.images["hub/gateway"] and "1.0" in fake.images["hub/gateway"]


def test_only_our_own_pin_tags_are_not_audited(registry: TestClient, db_session: Session) -> None:  # noqa: F811
    from app.audit.models import AuditEvent
    from app.registry.catalog import CatalogService

    gone = str(uuid.uuid4())  # a token deleted with its organization
    target = {"repository": "hub/gateway", "tag": "meteorcloud-pin-mine", "digest": "sha256:" + "a" * 64}
    CatalogService(db_session, registry_settings(), FakeRegistry()).handle_events(
        [{"action": "push", "target": target, "actor": {"name": name}} for name in ("meteorcloud", gone)]
    )
    [row] = db_session.scalars(select(AuditEvent).where(AuditEvent.action == "hub_image.push")).all()
    assert row.actor_type == "system" and row.metadata_["token"] == gone


def test_the_installers_password_pushes_only_meteorclouds_own_images(
    registry: TestClient,  # noqa: F811
    db_session: Session,
) -> None:
    key = "installer-key"
    grant = sign_platform_push_grant(
        db_session, registry_settings(), key_sha256=hashlib.sha256(key.encode()).hexdigest()
    )
    db_session.commit()
    # The grant is printed on the server, so it opens nothing without the key.
    for useless in (grant, f"{grant}.", f"{grant}.other-key"):
        assert _login(registry, useless).status_code == 401
    password = f"{grant}.{key}"
    empty = sign_platform_push_grant(db_session, registry_settings(), key_sha256=hashlib.sha256(b"").hexdigest())
    assert _login(registry, f"{empty}.").status_code == 401
    allowed = _access(
        registry,
        db_session,
        password,
        "repository:hub/meteor-bridge:pull,push,delete",
        "repository:hub/other:pull,push",
        "repository:acme/app:pull,push",
        "registry:catalog:*",
    )
    assert allowed == {"hub/meteor-bridge": ["pull", "push"]}

    # Not while an organization owns the name.
    owner = create_user(db_session, email="early@example.com")
    early, _ = create_org_with_owner(db_session, owner, slug="early")
    db_session.add(RegistryNamespace(name="hub", organization_id=early.id))
    db_session.commit()
    assert _access(registry, db_session, password, "repository:hub/meteor-bridge:pull,push") == {}
