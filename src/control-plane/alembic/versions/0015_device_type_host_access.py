"""Permission device_type.host_access: only owners and admins change a device type's stack host access.

Revision ID: 0015_device_type_host_access
Revises: 0014_drop_unused_artifact_kinds
Create Date: 2026-12-02 12:00:00.000000
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015_device_type_host_access"
down_revision: str | Sequence[str] | None = "0014_drop_unused_artifact_kinds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("owner", "admin")


def upgrade() -> None:
    bind = op.get_bind()
    permission_id = uuid.uuid4()
    bind.execute(
        sa.text(
            "INSERT INTO permissions (id, resource, action, label, description) "
            "VALUES (:id, 'device_type', 'host_access', 'Grant stack host access', "
            "'Change which devices, host paths, host networking and privileged mode stacks may use "
            "on a device type.')"
        ),
        {"id": permission_id},
    )
    bind.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT id, :id FROM roles WHERE is_system AND organization_id IS NULL AND key = ANY(:keys)"
        ),
        {"id": permission_id, "keys": list(ROLES)},
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE resource = 'device_type' AND action = 'host_access')"
    )
    op.execute("DELETE FROM permissions WHERE resource = 'device_type' AND action = 'host_access'")
