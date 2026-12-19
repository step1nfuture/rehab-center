"""Store an optional encrypted therapist name."""

from alembic import op
import sqlalchemy as sa


revision = "03a7815d90bf"
down_revision = "f1b3c70b968a"


def upgrade():
    op.add_column("users", sa.Column("therapist_name", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("users", "therapist_name")
