"""m4: the week each daily report was worked out from, to recalculate it on request (ADR 0064)

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-31 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Additive and nullable (ADR 0027): a job still on the old image never writes it, and a report
    # without one simply can't be recalculated.
    op.add_column("reports", sa.Column("saved_week", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("reports", "saved_week")
