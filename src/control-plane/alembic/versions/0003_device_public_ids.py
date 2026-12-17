"""Short public IDs for app addresses, for new and existing devices.

Revision ID: 0003_device_public_ids
Revises: 0002_app_certificates
Create Date: 2026-12-17 10:00:00.000000
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_device_public_ids"
down_revision: str | Sequence[str] | None = "0002_app_certificates"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As in app.devices.public_ids when this migration was written.
_ALPHABET = "23456789bcdfghjkmnpqrstvwxyz"
_LENGTH = 5


def upgrade() -> None:
    op.create_table(
        "device_public_ids",
        sa.Column("public_id", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("public_id"),
    )
    op.add_column("devices", sa.Column("public_id", sa.String(length=16), nullable=True))

    connection = op.get_bind()
    device_ids = list(connection.scalars(sa.text("SELECT id FROM devices")))
    public_ids: set[str] = set()
    while len(public_ids) < len(device_ids):
        public_ids.add("".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH)))
    issued = list(public_ids)
    connection.execute(
        sa.text("INSERT INTO device_public_ids (public_id) SELECT unnest(CAST(:public_ids AS text[]))"),
        {"public_ids": issued},
    )
    connection.execute(
        sa.text(
            "UPDATE devices SET public_id = new.public_id "
            "FROM unnest(CAST(:ids AS uuid[]), CAST(:public_ids AS text[])) AS new(id, public_id) "
            "WHERE devices.id = new.id"
        ),
        {"ids": device_ids, "public_ids": issued},
    )

    op.alter_column("devices", "public_id", nullable=False)
    op.create_unique_constraint("uq_devices_public_id", "devices", ["public_id"])
    op.create_foreign_key(
        "fk_devices_public_id", "devices", "device_public_ids", ["public_id"], ["public_id"], ondelete="RESTRICT"
    )


def downgrade() -> None:
    op.drop_constraint("fk_devices_public_id", "devices", type_="foreignkey")
    op.drop_constraint("uq_devices_public_id", "devices", type_="unique")
    op.drop_column("devices", "public_id")
    op.drop_table("device_public_ids")
