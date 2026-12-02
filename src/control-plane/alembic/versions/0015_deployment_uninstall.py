"""Uninstall a deployment from its devices.

Permission deployment.uninstall (owners and admins); developers may now roll back
(deployment.rollback). Device actions carry what a workload_uninstall needs: whether to
delete the workload's data, the desired revision it ends, and the Deploy it came from;
deployments.uninstalled_at says when its Uninstall was ordered.

Revision ID: 0015_deployment_uninstall
Revises: 0014_drop_unused_artifact_kinds
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0015_deployment_uninstall"
down_revision: str | Sequence[str] | None = "0014_drop_unused_artifact_kinds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LABEL = "Uninstall deployments"
DESCRIPTION = (
    "Remove a deployment's software from its devices: containers, images, units and files, and its data if asked."
)


def _link(bind: sa.Connection, permission: str, keys: list[str]) -> None:
    resource, action = permission.split(".")
    bind.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p "
            "WHERE r.is_system AND r.organization_id IS NULL AND r.key = ANY(:keys) "
            "AND p.resource = :resource AND p.action = :action "
            "AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_id = p.id)"
        ),
        {"keys": keys, "resource": resource, "action": action},
    )


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO permissions (id, resource, action, label, description) "
            "VALUES (:id, 'deployment', 'uninstall', :label, :description)"
        ),
        {"id": uuid.uuid4(), "label": LABEL, "description": DESCRIPTION},
    )
    _link(bind, "deployment.uninstall", ["owner", "admin"])
    _link(bind, "deployment.rollback", ["developer"])

    op.add_column(
        "device_actions",
        sa.Column("delete_data", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("device_actions", sa.Column("revision", sa.Integer(), nullable=True))
    op.add_column("deployments", sa.Column("uninstalled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "device_actions",
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("deployments.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("device_actions", "deployment_id")
    op.drop_column("device_actions", "revision")
    op.drop_column("deployments", "uninstalled_at")
    op.drop_column("device_actions", "delete_data")
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE resource = 'deployment' AND action = 'rollback') "
        "AND role_id IN (SELECT id FROM roles WHERE is_system AND organization_id IS NULL AND key = 'developer')"
    )
    op.execute("DELETE FROM permissions WHERE resource = 'deployment' AND action = 'uninstall'")
