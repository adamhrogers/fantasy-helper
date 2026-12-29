"""m4 takes for the rest of a season, with room for the reason (ADR 0013's 2026-12-29 update)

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
    # Every saved take already fits: it has days, no season, and a shorter text.
    op.add_column("takes", sa.Column("season", sa.Integer(), nullable=True))
    op.alter_column("takes", "horizon_days", existing_type=sa.INTEGER(), nullable=True)
    op.create_check_constraint(
        op.f("ck_takes_days_or_season"), "takes", "num_nonnulls(horizon_days, season) = 1"
    )
    op.drop_constraint(op.f("ck_takes_text_length"), "takes", type_="check")
    op.create_check_constraint(
        op.f("ck_takes_text_length"), "takes", "char_length(text) BETWEEN 1 AND 500"
    )


def downgrade() -> None:
    # Refused by the database while a season take or a longer text is saved: neither can be told
    # in the old shape, and a take is never edited or deleted.
    op.drop_constraint(op.f("ck_takes_text_length"), "takes", type_="check")
    op.create_check_constraint(
        op.f("ck_takes_text_length"), "takes", "char_length(text) BETWEEN 1 AND 280"
    )
    op.drop_constraint(op.f("ck_takes_days_or_season"), "takes", type_="check")
    op.alter_column("takes", "horizon_days", existing_type=sa.INTEGER(), nullable=False)
    op.drop_column("takes", "season")
