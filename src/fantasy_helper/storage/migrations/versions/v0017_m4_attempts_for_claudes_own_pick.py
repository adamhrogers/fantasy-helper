"""m4 the attempt log takes Claude's own add of the day (ADR 0067)

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-31 18:10:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_brain_attempts_purpose_known"


def _allow(purposes: str) -> None:
    op.drop_constraint(op.f(NAME), "brain_attempts", type_="check")
    op.create_check_constraint(op.f(NAME), "brain_attempts", f"purpose IN ({purposes})")


def upgrade() -> None:
    _allow("'report', 'preview', 'pick'")


def downgrade() -> None:
    # Refused by the database once a pick's attempt is saved: an attempt is never deleted.
    _allow("'report', 'preview'")
