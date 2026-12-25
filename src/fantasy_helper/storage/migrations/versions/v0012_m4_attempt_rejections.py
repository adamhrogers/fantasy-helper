"""m4 rewrite tracking: why a draft was rejected, and by which rules (ADR 0055)

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-25 00:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Additive and nullable (ADR 0027): attempts already saved are never edited, so they stay
    # NULL, and a job still on the old image doesn't write either column.
    op.add_column("brain_attempts", sa.Column("rules_version", sa.Text(), nullable=True))
    op.add_column("brain_attempts", sa.Column("rejections", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("brain_attempts", "rejections")
    op.drop_column("brain_attempts", "rules_version")
