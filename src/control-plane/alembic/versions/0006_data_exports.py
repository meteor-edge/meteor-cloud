"""Data exports: destinations (customer buckets) and exports of app data, plus their permissions.

Revision ID: 0006_data_exports
Revises: 0005_application_rate_limits
Create Date: 2026-12-21 09:00:00.000000
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_data_exports"
down_revision: str | Sequence[str] | None = "0005_application_rate_limits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSIONS: tuple[tuple[str, str, str, str], ...] = (
    ("export", "read", "View data exports", "See where app data is exported, and each export's status."),
    (
        "export",
        "manage",
        "Manage data exports",
        "Add buckets with their keys, and create, switch on, pause and delete exports of app data.",
    ),
)
ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "owner": ("export.read", "export.manage"),
    "admin": ("export.read", "export.manage"),
    "operator": ("export.read",),
    "developer": ("export.read",),
    "viewer": ("export.read",),
}


def upgrade() -> None:
    op.create_table(
        "export_destinations",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=16), server_default="s3", nullable=False),
        sa.Column("endpoint_url", sa.String(length=2048), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=False),
        sa.Column("bucket", sa.String(length=63), nullable=False),
        sa.Column("prefix", sa.String(length=512), server_default="", nullable=False),
        sa.Column("path_style", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("access_key_id", sa.String(length=256), nullable=False),
        sa.Column("secret_sealed", sa.LargeBinary(), nullable=False),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_ok", sa.Boolean(), nullable=True),
        sa.Column("last_test_error", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_export_destinations_org_name"),
    )
    op.create_index("ix_export_destinations_organization_id", "export_destinations", ["organization_id"])
    op.create_table(
        "data_exports",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("application_ids", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("streams", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("schedule", sa.String(length=16), server_default="hourly", nullable=False),
        sa.Column("state", sa.String(length=16), server_default="draft", nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exported_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rows_total", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("bytes_total", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("files_total", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["destination_id"], ["export_destinations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_data_exports_org_name"),
    )
    op.create_index("ix_data_exports_organization_id", "data_exports", ["organization_id"])
    op.create_index("ix_data_exports_destination_id", "data_exports", ["destination_id"])

    bind = op.get_bind()
    permission_ids: dict[str, uuid.UUID] = {}
    for resource, action, label, description in PERMISSIONS:
        permission_id = uuid.uuid4()
        bind.execute(
            sa.text(
                "INSERT INTO permissions (id, resource, action, label, description) "
                "VALUES (:id, :resource, :action, :label, :description)"
            ),
            {"id": permission_id, "resource": resource, "action": action, "label": label, "description": description},
        )
        permission_ids[f"{resource}.{action}"] = permission_id
    for key, names in ROLE_PERMISSIONS.items():
        role_id = bind.scalar(
            sa.text("SELECT id FROM roles WHERE key = :key AND is_system AND organization_id IS NULL"), {"key": key}
        )
        if role_id is None:
            continue
        for name in names:
            bind.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:role_id, :permission_id)"),
                {"role_id": role_id, "permission_id": permission_ids[name]},
            )


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE resource = 'export'")  # role_permissions cascade
    op.drop_index("ix_data_exports_destination_id", table_name="data_exports")
    op.drop_index("ix_data_exports_organization_id", table_name="data_exports")
    op.drop_table("data_exports")
    op.drop_index("ix_export_destinations_organization_id", table_name="export_destinations")
    op.drop_table("export_destinations")
