"""Artifacts carry install info: type becomes kind; source, spec and image fields (issue #165).

The kind values stay the same strings (they match release and workload kinds). Every
existing artifact is an uploaded file, so it gets source "file" and no spec.

Revision ID: 0010_artifact_kinds_and_specs
Revises: 0009_release_secrets
Create Date: 2026-11-30 23:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0010_artifact_kinds_and_specs"
down_revision: str | Sequence[str] | None = "0009_release_secrets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FILE_COLUMNS = ("file_name", "storage_key", "checksum_sha256")


def upgrade() -> None:
    op.drop_constraint("ck_artifacts_published_os_image", "artifacts", type_="check")
    op.drop_index("ix_artifacts_org_type", table_name="artifacts")
    op.drop_index("ix_artifacts_org_type_name_version", table_name="artifacts")
    op.alter_column("artifacts", "type", new_column_name="kind")

    op.add_column(
        "artifacts",
        sa.Column(
            "source",
            sa.Enum("file", "registry_image", "external_image", name="artifact_source", native_enum=False, length=32),
            server_default="file",
            nullable=False,
        ),
    )
    op.add_column("artifacts", sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("artifacts", sa.Column("image_ref", sa.String(length=512), nullable=True))
    op.add_column("artifacts", sa.Column("image_digest", sa.String(length=71), nullable=True))
    op.add_column(
        "artifacts",
        sa.Column("platforms", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
    )
    for column in _FILE_COLUMNS:
        op.alter_column("artifacts", column, nullable=True)

    op.create_check_constraint("ck_artifacts_published_os_image", "artifacts", "NOT published OR kind = 'os_image'")
    op.create_check_constraint(
        "ck_artifacts_file_source",
        "artifacts",
        "source <> 'file' OR (storage_key IS NOT NULL AND file_name IS NOT NULL AND checksum_sha256 IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_artifacts_image_source",
        "artifacts",
        "source = 'file' OR (image_ref IS NOT NULL AND storage_key IS NULL AND kind = 'docker')",
    )
    op.create_check_constraint(
        "ck_artifacts_registry_image_digest",
        "artifacts",
        "source <> 'registry_image' OR image_digest IS NOT NULL",
    )
    op.create_index("ix_artifacts_org_kind", "artifacts", ["organization_id", "kind"], unique=False)
    op.create_index(
        "ix_artifacts_org_kind_name_version",
        "artifacts",
        ["organization_id", "kind", sa.literal_column("lower(name)"), sa.literal_column("lower(version)")],
        unique=False,
    )


def downgrade() -> None:
    # Image artifacts have no file and cannot be represented before this revision.
    op.execute("DELETE FROM artifacts WHERE source <> 'file'")
    op.drop_index("ix_artifacts_org_kind_name_version", table_name="artifacts")
    op.drop_index("ix_artifacts_org_kind", table_name="artifacts")
    for name in (
        "ck_artifacts_registry_image_digest",
        "ck_artifacts_image_source",
        "ck_artifacts_file_source",
        "ck_artifacts_published_os_image",
    ):
        op.drop_constraint(name, "artifacts", type_="check")
    for column in _FILE_COLUMNS:
        op.alter_column("artifacts", column, nullable=False)
    for column in ("platforms", "image_digest", "image_ref", "spec", "source"):
        op.drop_column("artifacts", column)
    op.alter_column("artifacts", "kind", new_column_name="type")
    op.create_check_constraint("ck_artifacts_published_os_image", "artifacts", "NOT published OR type = 'os_image'")
    op.create_index("ix_artifacts_org_type", "artifacts", ["organization_id", "type"], unique=False)
    op.create_index(
        "ix_artifacts_org_type_name_version",
        "artifacts",
        ["organization_id", "type", sa.literal_column("lower(name)"), sa.literal_column("lower(version)")],
        unique=False,
    )
