"""add_sessions_test_plan_columns

Revision ID: f3a4b5c6d7e8
Revises: d5e6f7a8b9c0
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3a4b5c6d7e8"
down_revision: str | Sequence[str] | None = "d5e6f7a8b9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "sessions",
        sa.Column("test_plan", sa.Text(), nullable=True),
    )
    op.add_column(
        "sessions",
        sa.Column("test_plan_posted", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("sessions", "test_plan_posted")
    op.drop_column("sessions", "test_plan")
