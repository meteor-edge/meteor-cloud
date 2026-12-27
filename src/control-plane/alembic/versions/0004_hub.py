"""MeteorHub: hub artifacts, the local broker's logins, and the hub permissions.

Revision ID: 0004_hub
Revises: 0009_silence_device_groups
Create Date: 2026-12-23 14:00:00.000000

"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_hub"
down_revision: str | Sequence[str] | None = "0009_silence_device_groups"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here, like the catalog in 0001. action, label, description, system roles.
PERMISSIONS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "read",
        "View MeteorHub",
        "Browse the ready-made apps of MeteorHub and where they run.",
        ("owner", "admin", "operator", "developer", "viewer"),
    ),
    (
        "install",
        "Install MeteorHub apps",
        "Install ready-made apps from MeteorHub on devices. Also needs the right to create deployments.",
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
                "VALUES (:id, 'hub', :action, :label, :description)"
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
    op.add_column("artifacts", sa.Column("hub_app", sa.String(length=64), nullable=True))
    op.add_column("artifacts", sa.Column("hub_version", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_artifacts_org_hub_app",
        "artifacts",
        ["organization_id", "hub_app"],
        unique=False,
        postgresql_where=sa.text("hub_app IS NOT NULL"),
    )
    op.create_table(
        "hub_local_logins",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("sealed_password", sa.LargeBinary(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "username", name="uq_hub_local_logins_org_username"),
    )
    _add_permissions()


def downgrade() -> None:
    # Its role links go with it (ON DELETE CASCADE).
    op.execute("DELETE FROM permissions WHERE resource = 'hub'")
    op.drop_table("hub_local_logins")
    op.drop_index("ix_artifacts_org_hub_app", table_name="artifacts", postgresql_where=sa.text("hub_app IS NOT NULL"))
    op.drop_column("artifacts", "hub_version")
    op.drop_column("artifacts", "hub_app")
