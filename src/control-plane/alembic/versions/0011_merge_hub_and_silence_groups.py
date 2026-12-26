"""Join the MeteorHub migrations with the device groups of silences.

Revision ID: 0011_merge_hub_silence_groups
Revises: 0010_merge_hub_combined_alerts, 0009_silence_device_groups
Create Date: 2026-12-26 13:35:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0011_merge_hub_silence_groups"
down_revision: str | Sequence[str] | None = ("0010_merge_hub_combined_alerts", "0009_silence_device_groups")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
