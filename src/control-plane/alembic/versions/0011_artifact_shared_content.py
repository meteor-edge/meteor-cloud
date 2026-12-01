"""Versions of one artifact can share stored content (issue #165).

"New version with changed settings" makes a new artifact row that points to the same
object as the version it came from, so a storage key is no longer unique. The object
is deleted with the last artifact that uses it.

Revision ID: 0011_artifact_shared_content
Revises: 0010_artifact_kinds_and_specs
Create Date: 2026-12-01 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0011_artifact_shared_content"
down_revision: str | Sequence[str] | None = "0010_artifact_kinds_and_specs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("uq_artifacts_storage_key", "artifacts", type_="unique")
    op.create_index("ix_artifacts_storage_key", "artifacts", ["storage_key"])


def downgrade() -> None:
    op.drop_index("ix_artifacts_storage_key", table_name="artifacts")
    # Fails while two versions share content; delete the derived versions first.
    op.create_unique_constraint("uq_artifacts_storage_key", "artifacts", ["storage_key"])
