"""m4 takes in the user's own words, also for the rest of a season (ADR 0013's 2026-12-29 update)

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-29 03:15:39.131114
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every saved take already fits: it has every field, days and no season, and a shorter text.
    op.alter_column("takes", "direction", existing_type=sa.TEXT(), nullable=True)
    op.alter_column("takes", "conviction", existing_type=sa.INTEGER(), nullable=True)
    op.add_column("takes", sa.Column("season", sa.Integer(), nullable=True))
    op.alter_column("takes", "horizon_days", existing_type=sa.INTEGER(), nullable=True)
    op.create_check_constraint(
        op.f("ck_takes_days_or_season"), "takes", "num_nonnulls(horizon_days, season) = 1"
    )
    op.drop_constraint(op.f("ck_takes_text_length"), "takes", type_="check")
    op.create_check_constraint(
        op.f("ck_takes_text_length"), "takes", "char_length(text) BETWEEN 1 AND 1000"
    )


def downgrade() -> None:
    # Refused by the database while a take is saved that the old shape can't tell (for a season,
    # longer, or without a direction or how sure): a take is never edited or deleted.
    op.drop_constraint(op.f("ck_takes_text_length"), "takes", type_="check")
    op.create_check_constraint(
        op.f("ck_takes_text_length"), "takes", "char_length(text) BETWEEN 1 AND 280"
    )
    op.drop_constraint(op.f("ck_takes_days_or_season"), "takes", type_="check")
    op.alter_column("takes", "horizon_days", existing_type=sa.INTEGER(), nullable=False)
    op.drop_column("takes", "season")
    op.alter_column("takes", "conviction", existing_type=sa.INTEGER(), nullable=False)
    op.alter_column("takes", "direction", existing_type=sa.TEXT(), nullable=False)
