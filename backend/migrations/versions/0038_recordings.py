"""The recorder tab's recordings (trading/recorder.py), and which recording each saved book is for

recordings: a game (its Kalshi event and Polymarket game) recorded from its start, or a Bitcoin series
(Kalshi's, e.g. KXBTC15M) recorded market after market until stopped. book_history.recording_id: the
recording a row was saved for (null: saved before recordings, when it recorded on its own).

Revision ID: 0038
Revises: 0037
Created: 2026-12-13
"""

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS recordings (
            id serial PRIMARY KEY,
            kind text NOT NULL,
            kalshi_id text,
            polymarket_id text,
            label text,
            start_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            stopped_at timestamptz,
            ended_at timestamptz
        )
    """)
    op.execute("ALTER TABLE book_history ADD COLUMN IF NOT EXISTS recording_id integer")
    op.execute("CREATE INDEX IF NOT EXISTS book_history_recording ON book_history (recording_id, at)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS book_history_recording")
    op.execute("ALTER TABLE book_history DROP COLUMN IF EXISTS recording_id")
    op.execute("DROP TABLE IF EXISTS recordings")
