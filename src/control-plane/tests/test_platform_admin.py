"""Platform admins open every organization, audited, without managing its people."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from app.artifacts.service import DOWNLOAD_TICKET_TYPE, ArtifactService
from app.audit.models import AuditEvent
from app.authorization.platform import ACCESS_ACTION, PLATFORM_ADMIN_PERMISSIONS, virtual_membership
from app.cli.main import platform_admin
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, UnauthorizedError
from app.devices.models import Device
from app.identity.models import User
from app.tenancy.models import OrganizationMembership, OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user


def _setup(db: Session):
    owner = create_user(db, email="owner@example.com")
    org, _ = create_org_with_owner(db, owner, name="Customer", slug="customer")
    device = Device(organization_id=org.id, name="gw-1", is_enabled=True)
    db.add(device)
    admin = create_user(db, email="root@example.com")
    admin.is_superuser = True
    db.commit()
    return org, device


def test_permissions_leave_people_and_deletion_to_the_organization() -> None:
    assert "device.read" in PLATFORM_ADMIN_PERMISSIONS
    for kept in ("organization.delete", "member.invite", "member.update", "member.remove"):
        assert kept not in PLATFORM_ADMIN_PERMISSIONS


def test_platform_admin_lists_and_opens_every_organization(client: TestClient, db_session: Session) -> None:
    org, device = _setup(db_session)
    headers = auth_header(client, "root@example.com")

    listed = client.get("/api/v1/organizations", headers=headers).json()
    assert [(o["id"], o["access"], o["current_user_role"]) for o in listed] == [
        (str(org.id), "platform_admin", "admin")
    ]

    opened = client.get(f"/api/v1/organizations/{org.id}", headers=headers)
    assert opened.status_code == 200
    assert opened.json()["access"] == "platform_admin"

    devices = client.get(f"/api/v1/organizations/{org.id}/devices", headers=headers)
    assert devices.status_code == 200
    assert [d["id"] for d in devices.json()["items"]] == [str(device.id)]

    access = client.get("/api/v1/me/access", headers=headers).json()
    assert access["platform_admin"] is True
    assert [o["organization_id"] for o in access["organizations"]] == [str(org.id)]

    # Never stored: the organization's member list does not show the admin.
    admin_id = db_session.scalar(select(User.id).where(User.email == "root@example.com"))
    stored = select(OrganizationMembership).where(
        OrganizationMembership.organization_id == org.id, OrganizationMembership.user_id == admin_id
    )
    assert db_session.scalar(stored) is None


def test_platform_admin_changes_are_audited_in_the_organization(client: TestClient, db_session: Session) -> None:
    org, _device = _setup(db_session)
    headers = auth_header(client, "root@example.com")
    renamed = client.patch(f"/api/v1/organizations/{org.id}", headers=headers, json={"name": "Customer GmbH"})
    assert renamed.status_code == 200, renamed.text

    db_session.expire_all()
    rows = db_session.scalars(select(AuditEvent).where(AuditEvent.organization_id == org.id)).all()
    updated = [row for row in rows if row.action.startswith("organization.update")]
    assert updated and all(row.metadata_.get("access") == "platform_admin" for row in updated)


def test_reads_are_recorded_once_per_period(client: TestClient, db_session: Session) -> None:
    org, device = _setup(db_session)
    headers = auth_header(client, "root@example.com")
    # Only reads, never the organization page: the access is still in its audit log, once.
    for _ in range(3):
        assert client.get(f"/api/v1/organizations/{org.id}/devices/{device.id}", headers=headers).status_code == 200
    assert client.get("/api/v1/organizations", headers=headers).status_code == 200

    db_session.expire_all()
    rows = db_session.scalars(
        select(AuditEvent).where(AuditEvent.organization_id == org.id, AuditEvent.action == ACCESS_ACTION)
    ).all()
    assert len(rows) == 1
    assert rows[0].actor_user_id == db_session.scalar(select(User.id).where(User.email == "root@example.com"))


def test_listing_alone_records_nothing(client: TestClient, db_session: Session) -> None:
    org, _device = _setup(db_session)
    headers = auth_header(client, "root@example.com")
    assert client.get("/api/v1/organizations", headers=headers).status_code == 200
    assert client.get("/api/v1/me/access", headers=headers).status_code == 200
    db_session.expire_all()
    assert not db_session.scalars(select(AuditEvent).where(AuditEvent.action == ACCESS_ACTION)).all()


def test_a_disabled_membership_is_not_lifted(client: TestClient, db_session: Session) -> None:
    org, device = _setup(db_session)
    admin = db_session.scalar(select(User).where(User.email == "root@example.com"))
    membership = add_member(db_session, org, admin, OrganizationRole.VIEWER)
    membership.status = "disabled"
    db_session.commit()
    headers = auth_header(client, "root@example.com")
    assert client.get(f"/api/v1/organizations/{org.id}", headers=headers).status_code == 404
    assert client.get(f"/api/v1/organizations/{org.id}/devices/{device.id}", headers=headers).status_code == 404
    assert client.get("/api/v1/organizations", headers=headers).json() == []


def test_a_disabled_membership_ends_open_download_links(db_session: Session) -> None:
    org, _ = _setup(db_session)
    admin = db_session.scalar(select(User).where(User.email == "root@example.com"))
    assert admin is not None
    service, artifact_id = ArtifactService(db_session, Mock()), uuid.uuid4()
    ticket = {"organization_id": org.id, "artifact_id": artifact_id}
    claims = {"typ": DOWNLOAD_TICKET_TYPE, "oid": str(org.id), "aid": str(artifact_id), "uid": str(admin.id)}
    ticket["ticket"] = jwt.encode(claims, get_settings().jwt_secret_key, algorithm=get_settings().jwt_algorithm)
    with pytest.raises(NotFoundError):  # the link is good, there is just no such artifact
        service.open_download_with_ticket(**ticket)
    add_member(db_session, org, admin, OrganizationRole.VIEWER).status = "disabled"
    db_session.commit()
    with pytest.raises(UnauthorizedError):
        service.open_download_with_ticket(**ticket)


def test_platform_admin_cannot_delete_or_manage_people(client: TestClient, db_session: Session) -> None:
    org, _device = _setup(db_session)
    member = create_user(db_session, email="member@example.com")
    membership = add_member(db_session, org, member, OrganizationRole.VIEWER)
    headers = auth_header(client, "root@example.com")

    assert client.delete(f"/api/v1/organizations/{org.id}", headers=headers).status_code == 403
    invite = client.post(
        f"/api/v1/organizations/{org.id}/members", headers=headers, json={"email": "root@example.com", "role": "owner"}
    )
    assert invite.status_code == 403
    change = client.patch(
        f"/api/v1/organizations/{org.id}/members/{membership.id}", headers=headers, json={"role": "admin"}
    )
    assert change.status_code == 403
    assert client.delete(f"/api/v1/organizations/{org.id}/members/{membership.id}", headers=headers).status_code == 403
    assert client.post(f"/api/v1/organizations/{org.id}/leave", headers=headers).status_code == 409


def test_member_keeps_their_own_role_in_their_organization(client: TestClient, db_session: Session) -> None:
    org, _device = _setup(db_session)
    admin = db_session.scalar(select(User).where(User.email == "root@example.com"))
    own, _ = create_org_with_owner(db_session, admin, name="Platform", slug="platform")
    headers = auth_header(client, "root@example.com")
    listed = client.get("/api/v1/organizations", headers=headers).json()
    assert [(o["slug"], o["access"]) for o in listed] == [("platform", "member"), ("customer", "platform_admin")]
    # Owner of their own organization: deleting it is still allowed there.
    assert client.delete(f"/api/v1/organizations/{own.id}", headers=headers).status_code == 204


def test_normal_users_do_not_see_other_organizations(client: TestClient, db_session: Session) -> None:
    org, device = _setup(db_session)
    create_user(db_session, email="other@example.com")
    headers = auth_header(client, "other@example.com")
    assert client.get("/api/v1/organizations", headers=headers).json() == []
    assert client.get(f"/api/v1/organizations/{org.id}", headers=headers).status_code == 404
    assert client.get(f"/api/v1/organizations/{org.id}/devices/{device.id}", headers=headers).status_code == 404
    assert client.get("/api/v1/me/access", headers=headers).json()["platform_admin"] is False


def test_inactive_platform_admin_gets_nothing(client: TestClient, db_session: Session) -> None:
    org, _device = _setup(db_session)
    headers = auth_header(client, "root@example.com")
    admin = db_session.scalar(select(User).where(User.email == "root@example.com"))
    admin.is_superuser = False
    db_session.commit()
    assert client.get(f"/api/v1/organizations/{org.id}", headers=headers).status_code == 404
    assert client.get("/api/v1/organizations", headers=headers).json() == []


def test_cli_grants_and_revokes(db_session: Session, monkeypatch, capsys) -> None:
    create_user(db_session, email="ops@example.com")
    monkeypatch.setattr("app.cli.main.SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)

    assert platform_admin("add", "ops@example.com") == 0
    user = db_session.scalar(select(User).where(User.email == "ops@example.com"))
    assert user.is_superuser is True
    assert user.token_version == 1
    assert platform_admin("list", None) == 0
    assert "ops@example.com" in capsys.readouterr().out
    assert platform_admin("remove", "ops@example.com") == 0
    assert user.is_superuser is False
    assert platform_admin("add", "nobody@example.com") == 1
    actions = db_session.scalars(select(AuditEvent.action).where(AuditEvent.resource_id == str(user.id))).all()
    assert {"platform_admin.granted", "platform_admin.revoked"} <= set(actions)
    assert uuid.UUID(str(user.id))


def test_recording_an_access_needs_no_second_pool_connection_and_writes_once(db_session: Session) -> None:
    org, _device = _setup(db_session)
    org_id = org.id
    admin_id = db_session.scalar(select(User.id).where(User.email == "root@example.com"))

    def request(_: int) -> bool:
        # As many requests at once as the pool has connections.
        with Session(engine) as session:
            return virtual_membership(session, user_id=admin_id, organization_id=org_id) is not None

    engine = create_engine(get_settings().database_url, pool_size=4, max_overflow=0, pool_timeout=2)
    try:
        with ThreadPoolExecutor(4) as threads:
            assert all(threads.map(request, range(4)))
    finally:
        engine.dispose()
    rows = db_session.scalars(select(AuditEvent.id).where(AuditEvent.action == ACCESS_ACTION)).all()
    assert len(rows) == 1


def test_a_grant_never_lowers_the_token_version(db_session: Session, monkeypatch) -> None:
    user = create_user(db_session, email="ops@example.com")
    monkeypatch.setattr("app.cli.main.SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    assert user.token_version == 0  # what this session knows
    with Session(db_session.get_bind()) as other:  # signed out everywhere twice meanwhile
        other.execute(update(User).where(User.id == user.id).values(token_version=2))
        other.commit()
    assert platform_admin("add", "ops@example.com") == 0
    db_session.refresh(user)
    assert user.token_version == 3
