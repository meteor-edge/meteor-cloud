"""Platform admins: users who may open every organization of the installation.

A platform admin is a user with ``is_superuser``, made on the server only
(``python -m app.cli platform-admin add <email>``), never through the API. In an
organization where they are not an active member they get a *virtual* membership:
it is built per request, never stored, and grants ``PLATFORM_ADMIN_PERMISSIONS`` on the
whole organization. Members and ownership stay with the organization's own people: a
platform admin cannot delete the organization or invite, change or remove members.

Every audit row written while a virtual membership is in use carries ``access=platform_admin``,
and the organization's audit log gets an ``organization.platform_admin_access`` row (at most one
per admin and organization every ``ACCESS_AUDIT_EVERY``), also for requests that only read.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.authorization.catalog import SYSTEM_ROLE_BY_KEY
from app.authorization.models import MembershipStatus, Role
from app.core.audit_context import current_request_context
from app.core.database import own_transaction_engine
from app.identity.models import User
from app.tenancy.models import Organization, OrganizationMembership

# Never a row in ``roles``: AuthzService answers its permissions from code.
PLATFORM_ADMIN_ROLE_ID = uuid.UUID("00000000-0000-4000-8000-00000000ad01")
PLATFORM_ADMIN_ROLE_NAME = "Platform admin"

PLATFORM_ADMIN_PERMISSIONS: frozenset[str] = SYSTEM_ROLE_BY_KEY["admin"].permissions - frozenset(
    {"organization.delete", "member.invite", "member.update", "member.remove"}
)

_VIRTUAL = "_meteor_platform_admin"

ACCESS_AUDIT_EVERY = timedelta(minutes=30)
ACCESS_ACTION = "organization.platform_admin_access"


def is_platform_admin(session: Session, user_id: uuid.UUID) -> bool:
    user = session.get(User, user_id)
    return bool(user is not None and user.is_active and user.is_superuser)


def is_virtual(membership: OrganizationMembership | None) -> bool:
    """Whether this membership is a platform admin's, built for the request."""
    return bool(membership is not None and getattr(membership, _VIRTUAL, False))


def virtual_membership(
    session: Session, *, user_id: uuid.UUID, organization_id: uuid.UUID, record: bool = True
) -> OrganizationMembership | None:
    """A platform admin's membership of an organization they have no membership row in.

    None when the user is not a platform admin or the organization does not exist. Marks the
    request's audit rows ``access=platform_admin`` and, unless ``record`` is false (listing
    organizations), records the access in the organization's audit log.
    """
    if not is_platform_admin(session, user_id) or session.get(Organization, organization_id) is None:
        return None
    # Key "admin" keeps code that reads ``membership.role`` working; the permissions come from
    # PLATFORM_ADMIN_PERMISSIONS (AuthzService.permission_ids_for_role), not from the admin role.
    role = Role(
        id=PLATFORM_ADMIN_ROLE_ID,
        organization_id=None,
        key="admin",
        name=PLATFORM_ADMIN_ROLE_NAME,
        description="Platform admin of this installation (not a member).",
        is_system=True,
    )
    membership = OrganizationMembership(
        id=uuid.uuid5(PLATFORM_ADMIN_ROLE_ID, f"{organization_id}:{user_id}"),
        organization_id=organization_id,
        user_id=user_id,
        role_id=PLATFORM_ADMIN_ROLE_ID,
        status=MembershipStatus.ACTIVE.value,
    )
    set_committed_value(membership, "role_ref", role)
    set_committed_value(membership, "bindings", [])
    setattr(membership, _VIRTUAL, True)
    context = current_request_context()
    if context is not None:
        context.metadata["access"] = "platform_admin"
    if record:
        _record_access(session, user_id=user_id, organization_id=organization_id)
    return membership


def _record_access(session: Session, *, user_id: uuid.UUID, organization_id: uuid.UUID) -> None:
    """Write the access row in its own transaction, so a request that only reads still leaves one."""
    from app.audit.models import AuditEvent
    from app.audit.service import AuditRecorder

    recent = (
        select(AuditEvent.id)
        .where(
            AuditEvent.organization_id == organization_id,
            AuditEvent.actor_user_id == user_id,
            AuditEvent.action == ACCESS_ACTION,
            AuditEvent.created_at >= datetime.now(UTC) - ACCESS_AUDIT_EVERY,
        )
        .limit(1)
    )
    if session.scalar(recent) is not None:
        return
    with Session(bind=own_transaction_engine) as own:
        # One of several requests at the same time writes the row.
        lock = func.hashtextextended(f"{ACCESS_ACTION}:{organization_id}:{user_id}", 0)
        own.execute(select(func.pg_advisory_xact_lock(lock)))
        if own.scalar(recent) is not None:
            return
        AuditRecorder(own).record(
            actor=own.get(User, user_id),
            organization_id=organization_id,
            action=ACCESS_ACTION,
            resource_type="organization",
            resource_id=organization_id,
        )
        own.commit()
