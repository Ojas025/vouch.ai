"""Add explicit submission response recipient identity."""

from alembic import op
import sqlalchemy as sa


revision = "6c1d9f4a7b22"
down_revision = "5b7c3a8e2d11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("submissions", sa.Column("recipient_id", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("submissions", "recipient_id")
