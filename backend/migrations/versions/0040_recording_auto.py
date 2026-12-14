"""Games recorded automatically (trading/recorder.py)

recording_auto: the instrument groups (football, basketball, ...) whose every game is recorded on its
own, from a little before its start until it's over. recordings.auto: a recording the recorder added
that way (not by its Record button).

Revision ID: 0040
Revises: 0039
Created: 2026-12-14
"""

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS recording_auto (
            group_name text PRIMARY KEY,
            added_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("ALTER TABLE recordings ADD COLUMN IF NOT EXISTS auto boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE recordings DROP COLUMN IF EXISTS auto")
    op.execute("DROP TABLE IF EXISTS recording_auto")
