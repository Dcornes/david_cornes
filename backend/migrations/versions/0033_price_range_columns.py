"""The price range's columns, as 0031 and 0032 now have them

0031 was first applied with min_mid_cents and max_mid_cents (a mid range), then changed to
min_bid_cents, max_ask_cents, skip_mid_from_cents and skip_mid_to_cents. A database that ran the
first version has the old two and none of the new four: this drops the old ones (never used: the
mid range was replaced before any was saved) and adds whichever of the new ones are missing. On a
database that ran 0031 as it is now, it changes nothing.

Revision ID: 0033
Revises: 0032
Created: 2026-12-12
"""

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

COLUMNS = ("min_bid_cents", "max_ask_cents", "skip_mid_from_cents", "skip_mid_to_cents")


def upgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS min_mid_cents")
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS max_mid_cents")
    for column in COLUMNS:
        op.execute(f"ALTER TABLE auto_trading_settings ADD COLUMN IF NOT EXISTS {column} numeric(5, 2)")


def downgrade() -> None:
    pass  # 0031's downgrade drops these columns
