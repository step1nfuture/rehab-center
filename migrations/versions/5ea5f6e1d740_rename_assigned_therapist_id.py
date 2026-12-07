"""Rename the therapist column while preserving existing assignments."""

import sqlalchemy as sa
from alembic import op


revision = "5ea5f6e1d740"
down_revision = "48e092ad6c67"
branch_labels = None
depends_on = None


def _rename(old_column, new_column, old_index, new_index):
    with op.batch_alter_table("rehab_requests") as batch:
        batch.drop_index(old_index)
        batch.drop_constraint(op.f(f"fk_rehab_requests_{old_column}_users"), type_="foreignkey")
        batch.alter_column(old_column, new_column_name=new_column, existing_type=sa.Integer(), existing_nullable=True)
    with op.batch_alter_table("rehab_requests") as batch:
        batch.create_foreign_key(op.f(f"fk_rehab_requests_{new_column}_users"), "users", [new_column], ["id"])
        batch.create_index(new_index, [new_column, "created_at"])


def upgrade():
    _rename(
        "therapist_id", "assigned_therapist_id",
        "ix_rehab_requests_therapist_created", "ix_rehab_requests_assigned_therapist_created",
    )


def downgrade():
    _rename(
        "assigned_therapist_id", "therapist_id",
        "ix_rehab_requests_assigned_therapist_created", "ix_rehab_requests_therapist_created",
    )
