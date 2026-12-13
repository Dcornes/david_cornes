"""Settings per instrument group, and each order's instrument group

group_options (auto_trading_settings): each instrument group's own values for the settings tab's
resting-order and risky-price settings (auto_trader.GROUP_KEYS), over the rest for its markets; {}:
the same for every group.

instrument_group (orders): its market's group (auto_trader.INSTRUMENT_GROUPS), saved when placed.
Orders from before are filled in from their market's name where that's plain: BTC's by kind, a
game's by its Kalshi ticker; the rest stay null.

Revision ID: 0030
Revises: 0029
Created: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings",
                  sa.Column("group_options", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("orders", sa.Column("instrument_group", sa.Text))
    op.create_index("ix_orders_instrument_group", "orders", ["instrument_group"])
    op.execute("""
        UPDATE orders SET instrument_group = CASE
            WHEN symbol LIKE 'BTC up 15m%' THEN 'btc_15m'
            WHEN symbol LIKE 'BTC %' AND symbol LIKE '% 5PM ET %' THEN 'btc_daily'
            WHEN symbol LIKE 'BTC %' THEN 'btc_hourly'
            WHEN ticker LIKE 'KXNFL%' OR ticker LIKE 'KXNCAAF%' THEN 'football'
            WHEN ticker LIKE 'KXNBA%' OR ticker LIKE 'KXNCAAMB%' THEN 'basketball'
            WHEN ticker ~ '^KX(EPL|UCL|MLS)GAME' THEN 'soccer'
        END
        WHERE instrument_group IS NULL
    """)


def downgrade() -> None:
    op.drop_index("ix_orders_instrument_group", "orders")
    op.drop_column("orders", "instrument_group")
    op.drop_column("auto_trading_settings", "group_options")
