"""m4 standings: Sleeper season points by week, for true weekly finals (ADR 0069)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-31 20:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "standings",
        sa.Column("league_id", sa.Uuid(), nullable=False),
        sa.Column("team_external_id", sa.Text(), nullable=False),
        sa.Column("week", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("points_for", sa.Float(), nullable=False),
        sa.Column("points_against", sa.Float(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["league_id"],
            ["leagues.id"],
            name=op.f("fk_standings_league_id_leagues"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("league_id", "team_external_id", "week", name=op.f("pk_standings")),
    )
    # Supabase's Data API must not read it: row-level security on, no policies (CLAUDE.md).
    # Additive only (ADR 0027): the jobs and the API still on the old image never touch it.
    op.execute(sa.text('ALTER TABLE "standings" ENABLE ROW LEVEL SECURITY'))


def downgrade() -> None:
    op.drop_table("standings")
