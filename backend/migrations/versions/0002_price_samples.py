"""price_samples: the markets pages' chart history, one row per symbol, exchange and sample

Revision ID: 0002
Revises: 0001
Created: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "price_samples",
        sa.Column("page", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("venue", sa.Text(), nullable=False),
        sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bid", sa.Numeric(), nullable=True),
        sa.Column("ask", sa.Numeric(), nullable=True),
        sa.PrimaryKeyConstraint("page", "symbol", "venue", "sampled_at"),
    )
    op.create_index("price_samples_sampled_at", "price_samples", ["sampled_at"])


def downgrade() -> None:
    op.drop_index("price_samples_sampled_at", table_name="price_samples")
    op.drop_table("price_samples")
