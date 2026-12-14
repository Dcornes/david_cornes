"""Resting orders' dynamic settings (trading/auto_trader.py's DYNAMIC_KEYS), saved together.

Revision ID: 0046
Revises: 0045
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("dynamic_options", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "dynamic_options")
