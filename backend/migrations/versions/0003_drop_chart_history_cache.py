"""Remove the old chart history entries from cache_entries (now in price_samples)

Revision ID: 0003
Revises: 0002
Created: 2026-11-29
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM cache_entries WHERE key IN ('chart_history_markets', 'chart_history_predictions')")


def downgrade() -> None:
    pass  # the old entries were only an hour of prices; nothing to put back
