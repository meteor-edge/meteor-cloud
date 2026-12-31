"""MeteorHub apps come from artifacts of the hub's own organization.

Revision ID: 0008_hub_from_artifacts
Revises: 0007_artifact_app_page
Create Date: 2026-12-31 23:30:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_hub_from_artifacts"
down_revision: str | Sequence[str] | None = "0007_artifact_app_page"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REFERENCES = (
    ("artifact_id", "artifacts"),
    ("source_organization_id", "organizations"),
    ("source_artifact_id", "artifacts"),
)


def upgrade() -> None:
    op.add_column("organizations", sa.Column("is_hub_home", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_index(
        "uq_organizations_hub_home",
        "organizations",
        ["is_hub_home"],
        unique=True,
        postgresql_where=sa.text("is_hub_home"),
    )
    op.alter_column("hub_published_apps", "archive", existing_type=sa.LargeBinary(), nullable=True)
    op.alter_column("hub_published_apps", "checksum_sha256", existing_type=sa.String(length=64), nullable=True)
    op.drop_column("hub_published_apps", "size_bytes")
    op.add_column("hub_published_apps", sa.Column("shipped_version", sa.String(length=64), nullable=True))
    # Published from an upload before: still to be made an artifact (app/hub/home.py).
    op.add_column(
        "hub_published_apps", sa.Column("from_upload", sa.Boolean(), server_default=sa.true(), nullable=False)
    )
    op.alter_column("hub_published_apps", "from_upload", server_default=sa.false())
    for column, table in _REFERENCES:
        op.add_column("hub_published_apps", sa.Column(column, sa.UUID(), nullable=True))
        op.create_foreign_key(
            f"hub_published_apps_{column}_fkey", "hub_published_apps", table, [column], ["id"], ondelete="SET NULL"
        )
        op.create_index(f"ix_hub_published_apps_{column}", "hub_published_apps", [column])


def downgrade() -> None:
    # Apps that come with MeteorCloud had no row before.
    op.execute("DELETE FROM hub_published_apps WHERE archive IS NULL")
    for column, _ in reversed(_REFERENCES):
        op.drop_index(f"ix_hub_published_apps_{column}", table_name="hub_published_apps")
        op.drop_constraint(f"hub_published_apps_{column}_fkey", "hub_published_apps", type_="foreignkey")
        op.drop_column("hub_published_apps", column)
    op.drop_column("hub_published_apps", "from_upload")
    op.drop_column("hub_published_apps", "shipped_version")
    op.add_column("hub_published_apps", sa.Column("size_bytes", sa.Integer(), server_default="0", nullable=False))
    op.execute("UPDATE hub_published_apps SET size_bytes = octet_length(archive)")
    op.alter_column("hub_published_apps", "size_bytes", server_default=None)
    op.alter_column("hub_published_apps", "checksum_sha256", existing_type=sa.String(length=64), nullable=False)
    op.alter_column("hub_published_apps", "archive", existing_type=sa.LargeBinary(), nullable=False)
    op.drop_index("uq_organizations_hub_home", table_name="organizations")
    op.drop_column("organizations", "is_hub_home")
