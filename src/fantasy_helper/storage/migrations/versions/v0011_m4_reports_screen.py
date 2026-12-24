"""m4 redesign: what a league's main screen draws, saved with its daily report (ADR 0053)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-24 23:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Additive and nullable (ADR 0027): a job still on the old image never writes it, and the
    # reports already saved have no screen, so the app keeps showing their cards.
    op.add_column("reports", sa.Column("screen", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("reports", "screen")
