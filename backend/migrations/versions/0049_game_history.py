"""Recorded games' live state beside their books (trading/game_history.py)

game_history: a row each time a recorded game's live data changes (Kalshi's live data, the same the
trading screen shows): score, period and clock, possession, and for football the down, distance, yard
line and whether the team with the ball is in the red zone; `details` keeps the whole of what Kalshi
sent (power plays, reviews, timeouts...). game_history_events: each recorded Kalshi event (winner,
spread, total...) -> its game, to join a market's books to its game.

Revision ID: 0049
Revises: 0048
Created: 2026-12-14
"""

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS game_history (
            id bigserial PRIMARY KEY,
            milestone_id text NOT NULL,
            sport text NOT NULL,
            at timestamptz NOT NULL,
            exchange_at timestamptz,
            status text,
            period text,
            clock text,
            away_points integer,
            home_points integer,
            possession text,
            down integer,
            distance integer,
            yardline integer,
            ball_on text,
            goal_to_go boolean,
            red_zone boolean,
            last_play text,
            details jsonb
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS game_history_milestone_at ON game_history (milestone_id, at)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS game_history_events (
            event_ticker text PRIMARY KEY,
            milestone_id text NOT NULL,
            sport text NOT NULL,
            game_event_ticker text
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS game_history_events")
    op.execute("DROP TABLE IF EXISTS game_history")
