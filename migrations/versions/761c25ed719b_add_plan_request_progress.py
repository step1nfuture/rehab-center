"""Rename the plan request link and add the in-progress request status."""

import sqlalchemy as sa
from alembic import op


revision = "761c25ed719b"
down_revision = "5ea5f6e1d740"
branch_labels = None
depends_on = None

REQUESTS = sa.table("rehab_requests", sa.column("id", sa.Integer), sa.column("status", sa.String))
PLANS = sa.table("rehab_plans", sa.column("request_id", sa.Integer))


def _rename_link(old_name, new_name):
    with op.batch_alter_table("rehab_plans") as batch:
        batch.drop_constraint(op.f(f"uq_rehab_plans_{old_name}"), type_="unique")
        batch.drop_constraint(op.f(f"fk_rehab_plans_{old_name}_rehab_requests"), type_="foreignkey")
        batch.alter_column(old_name, new_column_name=new_name, existing_type=sa.Integer(), existing_nullable=True)
    with op.batch_alter_table("rehab_plans") as batch:
        batch.create_foreign_key(
            op.f(f"fk_rehab_plans_{new_name}_rehab_requests"), "rehab_requests", [new_name], ["id"],
        )
        batch.create_unique_constraint(op.f(f"uq_rehab_plans_{new_name}"), [new_name])


def _replace_status_check(condition):
    name = op.f("ck_rehab_requests_valid_status")
    with op.batch_alter_table("rehab_requests") as batch:
        batch.drop_constraint(name, type_="check")
        batch.create_check_constraint(name, condition)


def upgrade():
    _rename_link("rehab_request_id", "request_id")
    _replace_status_check("status IN ('submitted', 'assigned', 'in_progress', 'completed', 'declined')")
    op.execute(REQUESTS.update().where(
        REQUESTS.c.status == op.inline_literal("assigned"),
        sa.exists(sa.select(PLANS.c.request_id).where(PLANS.c.request_id == REQUESTS.c.id)),
    ).values(status=op.inline_literal("in_progress")))


def downgrade():
    op.execute(REQUESTS.update().where(
        REQUESTS.c.status == op.inline_literal("in_progress"),
    ).values(status=op.inline_literal("assigned")))
    _replace_status_check("status IN ('submitted', 'assigned', 'completed', 'declined')")
    _rename_link("request_id", "rehab_request_id")
