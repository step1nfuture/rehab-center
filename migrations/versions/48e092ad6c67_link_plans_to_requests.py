"""Link rehabilitation plans to their source requests."""

import sqlalchemy as sa
from alembic import op


revision = "48e092ad6c67"
down_revision = "32cc2734749d"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("rehab_plans") as batch:
        batch.add_column(sa.Column("rehab_request_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_rehab_plans_rehab_request_id_rehab_requests"),
            "rehab_requests", ["rehab_request_id"], ["id"],
        )
        batch.create_unique_constraint(op.f("uq_rehab_plans_rehab_request_id"), ["rehab_request_id"])


def downgrade():
    with op.batch_alter_table("rehab_plans") as batch:
        batch.drop_constraint(op.f("uq_rehab_plans_rehab_request_id"), type_="unique")
        batch.drop_constraint(op.f("fk_rehab_plans_rehab_request_id_rehab_requests"), type_="foreignkey")
        batch.drop_column("rehab_request_id")
