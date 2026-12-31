"""m4: every matchup's forecast each morning, to learn how wide one should be (ADR 0068)

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-31 20:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Additive only (ADR 0027): the jobs and the API still on the old image never touch it.
    op.create_table(
        "team_forecasts",
        sa.Column("league_id", sa.Uuid(), nullable=False),
        sa.Column("for_date", sa.Date(), nullable=False),
        sa.Column("team_external_id", sa.Text(), nullable=False),
        sa.Column("opponent_external_id", sa.Text(), nullable=False),
        sa.Column("period", sa.Integer(), nullable=False),
        sa.Column("points", sa.Float(), nullable=False),
        sa.Column("variance", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["league_id"],
            ["leagues.id"],
            name=op.f("fk_team_forecasts_league_id_leagues"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "league_id", "for_date", "team_external_id", name=op.f("pk_team_forecasts")
        ),
    )
    # Supabase's Data API must not read it: row-level security on, no policies (CLAUDE.md).
    op.execute(sa.text('ALTER TABLE "team_forecasts" ENABLE ROW LEVEL SECURITY'))


def downgrade() -> None:
    op.drop_table("team_forecasts")
