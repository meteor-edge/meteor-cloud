"""Permission device_type.host_access: setting what stacks may use of a device (owners and admins).

Revision ID: 0015_device_type_host_access
Revises: 0014_drop_unused_artifact_kinds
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

LABEL = "Set stack host access"
DESCRIPTION = (
    "Choose what stacks may use of a device type's devices: device files, host paths, host network, privileged."
)
ROLES = ["owner", "admin"]


def upgrade() -> None:
    bind = op.get_bind()
    permission_id = uuid.uuid4()
    bind.execute(
        sa.text(
            "INSERT INTO permissions (id, resource, action, label, description) "
            "VALUES (:id, 'device_type', 'host_access', :label, :description)"
        ),
        {"id": permission_id, "label": LABEL, "description": DESCRIPTION},
    )
    bind.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT id, :id FROM roles WHERE is_system AND organization_id IS NULL AND key = ANY(:keys)"
        ),
        {"id": permission_id, "keys": ROLES},
    )


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE resource = 'device_type' AND action = 'host_access'")
