"""add_sessions_active_steps_column

Revision ID: a5b6c7d8e9f0
Revises: f3a4b5c6d7e8
Create Date: 2026-12-11 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a5b6c7d8e9f0"
down_revision: str | Sequence[str] | None = "f3a4b5c6d7e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the agent steps a session currently runs concurrently."""
    op.add_column(
        "sessions",
        sa.Column("active_steps", JSONB(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    """Remove the concurrently active agent steps."""
    op.drop_column("sessions", "active_steps")
