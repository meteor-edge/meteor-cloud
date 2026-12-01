"""Registry pushes create artifact versions (issue #165, PR B).

Each pushed tag and digest becomes a docker artifact with source "registry_image". A tag pushed
again with other content gets a new row and the old one is marked tag_moved_at. Existing images
get their artifacts from the next registry comparison (artifact_digest is empty for them).

Revision ID: 0012_registry_image_artifacts
Revises: 0011_artifact_shared_content
Create Date: 2026-12-01 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_registry_image_artifacts"
down_revision: str | Sequence[str] | None = "0011_artifact_shared_content"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("tag_moved_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "uq_artifacts_registry_image",
        "artifacts",
        ["organization_id", sa.text("lower(name)"), sa.text("lower(version)"), "image_digest"],
        unique=True,
        postgresql_where=sa.text("source = 'registry_image'"),
    )
    op.add_column("container_images", sa.Column("artifact_digest", sa.String(length=71), nullable=True))


def downgrade() -> None:
    op.drop_column("container_images", "artifact_digest")
    op.drop_index("uq_artifacts_registry_image", table_name="artifacts")
    op.drop_column("artifacts", "tag_moved_at")
