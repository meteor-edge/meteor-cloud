"""Dashboards members build from their devices' metrics.

Revision ID: 0006_dashboards
Revises: 0005_service_uptime
Create Date: 2026-12-25 13:40:00.000000

"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_dashboards"
down_revision: str | Sequence[str] | None = "0005_service_uptime"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here, like the catalog in 0001. action, label, description, system roles.
PERMISSIONS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "read",
        "View dashboards",
        "Open dashboards. They show only devices within scope.",
        ("owner", "admin", "operator", "developer", "viewer"),
    ),
    (
        "manage",
        "Manage dashboards",
        "Create, change and delete shared dashboards.",
        ("owner", "admin", "operator", "developer"),
    ),
)


def _add_permissions() -> None:
    connection = op.get_bind()
    for action, label, description, roles in PERMISSIONS:
        permission_id = uuid.uuid4()
        connection.execute(
            sa.text(
                "INSERT INTO permissions (id, resource, action, label, description) "
                "VALUES (:id, 'dashboard', :action, :label, :description)"
            ),
            {"id": permission_id, "action": action, "label": label, "description": description},
        )
        connection.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_id) "
                "SELECT id, :id FROM roles WHERE is_system AND organization_id IS NULL AND key = ANY(:roles)"
            ),
            {"id": permission_id, "roles": list(roles)},
        )


def upgrade() -> None:
    op.create_table(
        "dashboards",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("panels", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("default_device_id", sa.UUID(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("updated_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["default_device_id"], ["devices.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_dashboards_organization_id", "dashboards", ["organization_id"])
    _add_permissions()


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE resource = 'dashboard')"
        )
    )
    connection.execute(sa.text("DELETE FROM permissions WHERE resource = 'dashboard'"))
    op.drop_index("ix_dashboards_organization_id", table_name="dashboards")
    op.drop_table("dashboards")
