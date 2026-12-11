"""add_sessions_labels_column

Revision ID: b6c7d8e9f0a1
Revises: a5b6c7d8e9f0
Create Date: 2026-12-11 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b6c7d8e9f0a1"
down_revision: str | Sequence[str] | None = "a5b6c7d8e9f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the flow labels a session carries."""
    op.add_column(
        "sessions",
        sa.Column("labels", JSONB(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    """Remove the session flow labels."""
    op.drop_column("sessions", "labels")
