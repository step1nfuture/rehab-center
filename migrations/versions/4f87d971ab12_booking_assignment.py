"""Link reservations to appointments and support cancelled requests."""

from datetime import timedelta, timezone
from collections import defaultdict
from alembic import op
import sqlalchemy as sa

revision = "4f87d971ab12"
down_revision = "03a7815d90bf"


def upgrade():
    with op.batch_alter_table("equipment_bookings") as batch:
        batch.add_column(sa.Column("plan_item_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_equipment_bookings_plan_item_id_plan_items", "plan_items",
                                 ["plan_item_id"], ["id"], ondelete="SET NULL")
        batch.create_unique_constraint("uq_equipment_bookings_plan_item_id", ["plan_item_id"])
    connection = op.get_bind()
    # Only associate unambiguous historical reservations. Preserve all other rows.
    meta = sa.MetaData()
    items = sa.Table("plan_items", meta, autoload_with=connection)
    plans = sa.Table("rehab_plans", meta, autoload_with=connection)
    bookings = sa.Table("equipment_bookings", meta, autoload_with=connection)
    candidates = defaultdict(list)
    for row in connection.execute(sa.select(items.c.id, plans.c.patient_id, items.c.equipment_id,
                                           items.c.scheduled_date, items.c.duration_minutes)
                                  .select_from(items.join(plans, items.c.plan_id == plans.c.id))):
        candidates[tuple(row)[1:]].append(row.id)
    matches = defaultdict(list)
    tz = timezone(timedelta(hours=3))
    for row in connection.execute(sa.select(bookings).order_by(bookings.c.starts_at)):
        start = row.starts_at.astimezone(tz) if row.starts_at.tzinfo else row.starts_at.replace(tzinfo=tz)
        key = (row.patient_id, row.equipment_id, start.date(), (row.ends_at - row.starts_at).total_seconds() / 60)
        if len(candidates[key]) == 1:
            matches[candidates[key][0]].append(row)
    occupied = defaultdict(list)
    for item_id, rows in matches.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        if any(start < row.ends_at and end > row.starts_at for start, end in occupied[row.patient_id]):
            continue
        connection.execute(bookings.update().where(bookings.c.id == row.id).values(plan_item_id=item_id))
        occupied[row.patient_id].append((row.starts_at, row.ends_at))
    if connection.dialect.name == "postgresql":
        op.execute("ALTER TABLE equipment_bookings ADD CONSTRAINT ex_equipment_bookings_patient_overlap "
                   "EXCLUDE USING gist (patient_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&) "
                   "WHERE (plan_item_id IS NOT NULL)")
    with op.batch_alter_table("rehab_requests") as batch:
        batch.drop_constraint(op.f("ck_rehab_requests_valid_status"), type_="check")
        batch.create_check_constraint("valid_status", "status IN ('submitted', 'assigned', 'in_progress', 'completed', 'declined', 'cancelled')")


def downgrade():
    op.execute("UPDATE rehab_requests SET status = 'declined' WHERE status = 'cancelled'")
    with op.batch_alter_table("rehab_requests") as batch:
        batch.drop_constraint(op.f("ck_rehab_requests_valid_status"), type_="check")
        batch.create_check_constraint("valid_status", "status IN ('submitted', 'assigned', 'in_progress', 'completed', 'declined')")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint("ex_equipment_bookings_patient_overlap", "equipment_bookings")
    with op.batch_alter_table("equipment_bookings") as batch:
        batch.drop_constraint("uq_equipment_bookings_plan_item_id", type_="unique")
        batch.drop_constraint("fk_equipment_bookings_plan_item_id_plan_items", type_="foreignkey")
        batch.drop_column("plan_item_id")

