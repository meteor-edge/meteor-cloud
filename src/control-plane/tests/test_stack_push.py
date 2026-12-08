"""`meteorcli stack push`: registry tokens with the access "stack" save stack versions."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.tenancy.models import OrganizationMembership, OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_registry import HOST, _access, registry_settings
from tests.test_registry_catalog import FakeRegistry
from tests.test_stacks import CAMERA, _setup, fake_registry, stacks  # noqa: F401  (fixtures)

URL = "/api/v1/registry/stacks"


@pytest.fixture
def pushing(client: TestClient, stacks: list[str]) -> TestClient:  # noqa: F811
    client.app.dependency_overrides[get_settings] = lambda: registry_settings()
    return client


def _token(client: TestClient, org, headers, **body) -> str:
    response = client.post(
        f"/api/v1/organizations/{org.id}/registry/tokens",
        headers=headers,
        json={"name": "ci", "access": "stack", **body},
    )
    assert response.status_code == 201, response.text
    return response.json()["token"]


def test_stack_token_saves_versions_and_reads_them_back(
    pushing: TestClient,
    db_session: Session,
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(pushing, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    fake_registry.push("acme/camera-app", "1.5", seed="c")
    secret = _token(pushing, org, headers, kind="robot")
    account = pushing.get("/api/v1/registry/account", auth=("meteorcli", secret)).json()
    assert account["access"] == "stack"

    first = pushing.post(URL, auth=("meteorcli", secret), json=CAMERA)
    assert first.status_code == 201, first.text
    assert first.json()["artifact"]["version"] == "1"
    bumped = {
        **CAMERA,
        "services": [{**CAMERA["services"][0], "image": f"{HOST}/acme/camera-app:1.5"}, CAMERA["services"][1]],
    }
    second = pushing.post(URL, auth=("meteorcli", secret), json=bumped)
    assert second.status_code == 201, second.text
    assert second.json()["artifact"]["version"] == "2"
    assert second.json()["artifact"]["spec"]["registry_images"] == [f"{HOST}/acme/camera-app:1.5@sha256:{'c' * 64}"]

    latest = pushing.get(f"{URL}/Camera-Stack", auth=("meteorcli", secret))
    assert latest.status_code == 200 and latest.json()["version"] == "2"
    listed = pushing.get(URL, auth=("meteorcli", secret)).json()
    assert [(item["name"], item["version"]) for item in listed] == [("camera-stack", "2")]
    assert pushing.get(f"{URL}/nope", auth=("meteorcli", secret)).status_code == 404

    row = db_session.get(Artifact, second.json()["artifact"]["id"])
    assert row.created_by_user_id is None  # a robot
    events = db_session.query(AuditEvent).filter_by(action="artifact.stack_save").all()
    assert len(events) == 2 and all(e.actor_type == "registry_token" for e in events)
    assert all(e.metadata_.get("registry_token_id") for e in events)
    # The stack shows up in the console like any other.
    page = pushing.get(f"/api/v1/organizations/{org.id}/artifacts", headers=headers, params={"kind": "docker_compose"})
    assert page.json()["total"] == 2


def test_other_tokens_and_passwords_cannot_save_stacks(
    pushing: TestClient,
    db_session: Session,
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(pushing, db_session)
    push_only = _token(pushing, org, headers, access="push")
    refused = pushing.post(URL, auth=("meteorcli", push_only), json=CAMERA)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "stack_push_not_allowed"
    assert pushing.get(URL, auth=("meteorcli", push_only)).status_code == 403
    assert pushing.post(URL, auth=("meteorcli", "rgt_" + "x" * 43), json=CAMERA).status_code == 401
    assert pushing.post(URL, json=CAMERA).status_code == 401
    assert pushing.post(URL, headers=headers, json=CAMERA).status_code == 401  # a console session is no token
    denied = db_session.query(AuditEvent).filter_by(action="artifact.stack_save", outcome="denied").count()
    assert denied == 2


def test_stack_access_is_never_a_registry_grant(
    pushing: TestClient,
    db_session: Session,
) -> None:
    org, headers = _setup(pushing, db_session)
    secret = _token(pushing, org, headers, kind="robot")
    # "stack" is MeteorCloud's own permission: a registry token never carries it.
    assert _access(pushing, db_session, secret, "repository:acme/app:pull,push,stack") == {
        "acme/app": ["pull", "push"]
    }


def test_personal_stack_token_follows_the_role(
    pushing: TestClient,
    db_session: Session,
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(pushing, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    dev = create_user(db_session, email="dev@example.com")
    membership = add_member(db_session, org, dev, OrganizationRole.DEVELOPER)
    dev_headers = auth_header(pushing, "dev@example.com")
    secret = _token(pushing, org, dev_headers)
    saved = pushing.post(URL, auth=("meteorcli", secret), json=CAMERA)
    assert saved.status_code == 201, saved.text
    assert db_session.get(Artifact, saved.json()["artifact"]["id"]).created_by_user_id == dev.id

    viewer = add_member(db_session, org, create_user(db_session, email="v@example.com"), OrganizationRole.VIEWER)
    assert viewer is not None
    refused = pushing.post(
        f"/api/v1/organizations/{org.id}/registry/tokens",
        headers=auth_header(pushing, "v@example.com"),
        json={"name": "ci", "access": "stack"},
    )
    assert refused.status_code == 403

    # Demoted: the token keeps pulling but no longer saves stacks.
    from app.authorization.roles import get_system_role_id

    db_session.execute(
        update(OrganizationMembership)
        .where(OrganizationMembership.id == membership.id)
        .values(role_id=get_system_role_id(db_session, "viewer"))
    )
    db_session.commit()
    assert pushing.post(URL, auth=("meteorcli", secret), json=CAMERA).status_code == 403
    assert pushing.get("/api/v1/registry/account", auth=("meteorcli", secret)).json()["access"] == "pull"


def test_a_prefixed_token_uses_only_its_repositories(
    pushing: TestClient,
    db_session: Session,
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(pushing, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    fake_registry.push("acme/team/web", "1.0")
    secret = _token(pushing, org, headers, kind="robot", repository_prefix="team")
    outside = pushing.post(URL, auth=("meteorcli", secret), json=CAMERA)
    assert outside.status_code == 403 and outside.json()["error"]["code"] == "image_not_allowed"
    # Refused before anything was written: no hidden pin tag in the other repository.
    assert fake_registry.list_tags("acme/camera-app") == ["1.4"]
    inside = {"name": "web", "services": [{"name": "web", "image": f"{HOST}/acme/team/web:1.0"}]}
    assert pushing.post(URL, auth=("meteorcli", secret), json=inside).status_code == 201
