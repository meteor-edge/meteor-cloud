"""Join the migrations of apps from artifacts with the ones before.

Revision ID: 0012_merge_hub_from_artifacts
Revises: 0011_merge_hub_silence_groups, 0008_hub_from_artifacts
Create Date: 2027-01-01 00:15:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0012_merge_hub_from_artifacts"
down_revision: str | Sequence[str] | None = ("0011_merge_hub_silence_groups", "0008_hub_from_artifacts")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
