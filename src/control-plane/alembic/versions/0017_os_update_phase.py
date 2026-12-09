"""A/B OS updates (docs/fleet/os-updates.md).

- ``device_software.phase``: the phase of the update a device reports.
- ``uq_artifacts_registry_image`` gains ``kind``: a pushed Kairos image (kind ``docker``) can get an
  ``os_update`` version with the same tag.
- ``ck_artifacts_image_source`` lets an image artifact be ``os_update`` (a Kairos OS update).

Revision ID: 0017_os_update_phase
Revises: 0016_deployment_uninstall
Create Date: 2026-11-30 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0017_os_update_phase"
down_revision: str | Sequence[str] | None = "0016_deployment_uninstall"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _registry_index(*columns: str) -> None:
    op.create_index(
        "uq_artifacts_registry_image",
        "artifacts",
        ["organization_id", *columns, sa.text("lower(name)"), sa.text("lower(version)"), "image_digest"],
        unique=True,
        postgresql_where=sa.text("source = 'registry_image'"),
    )


def _image_source_check(kinds: str) -> None:
    op.drop_constraint("ck_artifacts_image_source", "artifacts", type_="check")
    op.create_check_constraint(
        "ck_artifacts_image_source",
        "artifacts",
        f"source = 'file' OR (image_ref IS NOT NULL AND storage_key IS NULL AND kind IN ({kinds}))",
    )


def upgrade() -> None:
    op.add_column("device_software", sa.Column("phase", sa.String(32), nullable=True))
    op.drop_index("uq_artifacts_registry_image", table_name="artifacts")
    _registry_index("kind")
    _image_source_check("'docker', 'os_update'")


def downgrade() -> None:
    # The application before this revision has no os_update kind: reading any such row would
    # fail. Remove OS updates and what refers to them, uploaded files too (their stored
    # objects stay in object storage, unreferenced).
    op.execute("DELETE FROM device_software WHERE kind = 'os_update'")
    op.execute("DELETE FROM deployments WHERE kind = 'os_update'")
    op.execute("DELETE FROM artifacts WHERE kind = 'os_update'")
    _image_source_check("'docker'")
    op.drop_index("uq_artifacts_registry_image", table_name="artifacts")
    _registry_index()
    op.drop_column("device_software", "phase")
