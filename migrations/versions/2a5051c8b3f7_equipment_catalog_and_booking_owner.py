"""Use the available state and record the account that booked each slot."""

import sqlalchemy as sa
from alembic import op


revision = "2a5051c8b3f7"
down_revision = "761c25ed719b"
branch_labels = None
depends_on = None

EQUIPMENT = sa.table("equipment", sa.column("condition", sa.String))
BOOKINGS = sa.table("equipment_bookings", sa.column("patient_id", sa.Integer), sa.column("booked_by_id", sa.Integer))
PATIENTS = sa.table("patients", sa.column("id", sa.Integer), sa.column("user_id", sa.Integer))


def _change_available_state(before, after):
    name = op.f("ck_equipment_valid_condition")
    with op.batch_alter_table("equipment") as batch:
        batch.drop_constraint(name, type_="check")
        batch.alter_column("condition", existing_type=sa.String(16), server_default=after)
    op.execute(EQUIPMENT.update().where(EQUIPMENT.c.condition == op.inline_literal(before))
               .values(condition=op.inline_literal(after)))
    with op.batch_alter_table("equipment") as batch:
        batch.create_check_constraint(name, f"condition IN ('{after}', 'maintenance', 'out_of_service')")


def upgrade():
    _change_available_state("operational", "available")
    with op.batch_alter_table("equipment_bookings") as batch:
        batch.add_column(sa.Column("booked_by_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_equipment_bookings_booked_by_id_users"), "users", ["booked_by_id"], ["id"],
        )
        batch.create_index("ix_equipment_bookings_booker_start", ["booked_by_id", "starts_at"])
    owner = sa.select(PATIENTS.c.user_id).where(PATIENTS.c.id == BOOKINGS.c.patient_id).scalar_subquery()
    op.execute(BOOKINGS.update().values(booked_by_id=owner))


def downgrade():
    with op.batch_alter_table("equipment_bookings") as batch:
        batch.drop_index("ix_equipment_bookings_booker_start")
        batch.drop_constraint(op.f("fk_equipment_bookings_booked_by_id_users"), type_="foreignkey")
        batch.drop_column("booked_by_id")
    _change_available_state("available", "operational")
