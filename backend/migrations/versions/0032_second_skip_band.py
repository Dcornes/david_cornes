"""A second band of mids for the auto trader to skip

skip_mid2_from_cents and skip_mid2_to_cents (auto_trading_settings): like skip_mid_from_cents and
skip_mid_to_cents (0031), a band of market mids it doesn't quote or trade, in cents; null: off.

Revision ID: 0032
Revises: 0031
Created: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("skip_mid2_from_cents", sa.Numeric(5, 2)))
    op.add_column("auto_trading_settings", sa.Column("skip_mid2_to_cents", sa.Numeric(5, 2)))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "skip_mid2_to_cents")
    op.drop_column("auto_trading_settings", "skip_mid2_from_cents")
