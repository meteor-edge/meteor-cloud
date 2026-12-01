"""Drop the artifact kinds nothing installs: firmware, configuration and other.

The kind column is a VARCHAR (no database enum or constraint), so only rows of those kinds
need to go. There is no production data yet; their device type links go with them
(ON DELETE CASCADE). Stored files are not removed here.

Revision ID: 0014_drop_unused_artifact_kinds
Revises: 0013_deploy_from_artifacts
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014_drop_unused_artifact_kinds"
down_revision: str | Sequence[str] | None = "0013_deploy_from_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM artifacts WHERE kind IN ('firmware', 'configuration', 'other')")


def downgrade() -> None:
    # The kinds come back with the code; deleted rows do not.
    pass
