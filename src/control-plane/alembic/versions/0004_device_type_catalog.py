"""Device type families and badges, and the built-in device type catalog offers.

Revision ID: 0004_device_type_catalog
Revises: 0003_device_public_ids
Create Date: 2026-12-17 16:00:00.000000

The built-in types themselves are not inserted here: ``python -m app.cli
sync-device-types`` adds them to existing organizations (app/devices/catalog.py), so a
later catalog addition needs no migration.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_device_type_catalog"
down_revision: str | Sequence[str] | None = "0003_device_public_ids"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("device_types", sa.Column("family", sa.String(length=32), nullable=True))
    op.add_column("device_types", sa.Column("badge", sa.String(length=6), nullable=True))
    op.create_table(
        "device_type_catalog_offers",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("organization_id", "key"),
    )


def downgrade() -> None:
    op.drop_table("device_type_catalog_offers")
    op.drop_column("device_types", "badge")
    op.drop_column("device_types", "family")
