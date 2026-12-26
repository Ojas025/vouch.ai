"""Add artifact processing metadata."""

import sqlalchemy as sa

from alembic import op

revision = "5b7c3a8e2d11"
down_revision = "e81f4c2a9b10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run upgrade."""
    op.add_column("artifacts", sa.Column("file_name", sa.String(length=255), nullable=True))
    op.add_column(
        "artifacts",
        sa.Column("status", sa.String(length=20), server_default="stored", nullable=False),
    )
    op.add_column("artifacts", sa.Column("failure_reason", sa.String(length=100), nullable=True))


def downgrade() -> None:
    """Run downgrade."""
    op.drop_column("artifacts", "failure_reason")
    op.drop_column("artifacts", "status")
    op.drop_column("artifacts", "file_name")
