"""Auto-created applications may receive commands, like new ones.

Only rows still exactly as a Deploy created them are changed, so a permission
someone set on purpose stays as it is.

Revision ID: 0004_auto_apps_receive_commands
Revises: 0003_assistant_connected
Create Date: 2026-12-24 18:30:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_auto_apps_receive_commands"
down_revision: str | Sequence[str] | None = "0003_assistant_connected"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE applications
           SET permissions = jsonb_set(permissions, '{receive_commands}', 'true'::jsonb)
         WHERE description = 'Created automatically when this app was deployed.'
           AND permissions = jsonb_build_object(
                 'publish', jsonb_build_array(slug || '.**'),
                 'subscribe', jsonb_build_array(slug || '.**'),
                 'read', jsonb_build_array(slug || '.**'),
                 'receive_commands', false,
                 'send_commands', '[]'::jsonb)
        """
    )


def downgrade() -> None:
    # Data only: which rows were changed is not recorded, so nothing is undone.
    pass
