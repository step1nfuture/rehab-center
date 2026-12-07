"""Link rehabilitation requests to the assigned therapist."""

import sqlalchemy as sa
from alembic import op


revision = "32cc2734749d"
down_revision = "91dc47a0be62"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("rehab_requests") as batch:
        batch.add_column(sa.Column("therapist_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_rehab_requests_therapist_id_users"), "users", ["therapist_id"], ["id"],
        )
        batch.create_index("ix_rehab_requests_therapist_created", ["therapist_id", "created_at"])


def downgrade():
    op.execute("UPDATE rehab_requests SET status = 'submitted' "
               "WHERE status = 'assigned' AND therapist_id IS NOT NULL")
    with op.batch_alter_table("rehab_requests") as batch:
        batch.drop_index("ix_rehab_requests_therapist_created")
        batch.drop_constraint(op.f("fk_rehab_requests_therapist_id_users"), type_="foreignkey")
        batch.drop_column("therapist_id")
