"""Add patient rehabilitation requests."""

import sqlalchemy as sa
from alembic import op


revision = "91dc47a0be62"
down_revision = "8e54842e37c2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rehab_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("patient_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), server_default="submitted", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('submitted', 'assigned', 'completed', 'declined')",
            name=op.f("ck_rehab_requests_valid_status"),
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patients.id"], name=op.f("fk_rehab_requests_patient_id_patients"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rehab_requests")),
    )
    op.create_index("ix_rehab_requests_patient_created", "rehab_requests", ["patient_id", "created_at"])


def downgrade():
    op.drop_table("rehab_requests")
