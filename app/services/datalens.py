import csv
import hmac
from datetime import timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import func, select

from app import db
from app.models import Equipment, EquipmentBooking, PlanItem, ProgressRecord, RehabPlan
from app.services.equipment import BOOKING_TIMEZONE

PLAN_COLUMNS = (
    "plan_id", "patient_pseudo_id", "therapist_pseudo_id", "status", "start_date", "end_date",
    "start_month", "duration_days", "item_count", "completion_rate", "has_progress",
)
SESSION_COLUMNS = ("plan_id", "scheduled_date", "kind", "equipment_type", "status")
BOOKING_COLUMNS = ("equipment_id", "equipment_type", "starts_at", "duration_hours", "equipment_status")


def _pseudonym(salt, role, id_):
    return hmac.digest(salt, f"{role}:{id_}".encode("ascii"), "sha256").hex()


def _plan_rows(connection, salt):
    item_stats = select(
        PlanItem.plan_id,
        func.count().filter(PlanItem.status != "cancelled").label("item_count"),
        func.count().filter(PlanItem.status == "completed").label("completed_count"),
    ).group_by(PlanItem.plan_id).subquery()
    has_progress = select(ProgressRecord.id).where(ProgressRecord.plan_id == RehabPlan.id).exists()
    query = select(
        RehabPlan.id, RehabPlan.patient_id, RehabPlan.rehabilitologist_id, RehabPlan.status,
        RehabPlan.start_date, RehabPlan.end_date, item_stats.c.item_count,
        item_stats.c.completed_count, has_progress,
    ).outerjoin(item_stats, item_stats.c.plan_id == RehabPlan.id).order_by(RehabPlan.id)
    for plan_id, patient_id, therapist_id, status, start, end, total, completed, progress in connection.execute(query):
        yield (
            plan_id, _pseudonym(salt, "patient", patient_id), _pseudonym(salt, "therapist", therapist_id),
            status, start, end, start.replace(day=1), (end - start).days if end is not None else None,
            total or 0, completed / total if total else None, int(progress),
        )


def _session_rows(connection):
    query = select(
        PlanItem.plan_id, PlanItem.scheduled_date, PlanItem.kind, Equipment.equipment_type, PlanItem.status,
    ).outerjoin(Equipment, PlanItem.equipment_id == Equipment.id).order_by(
        PlanItem.plan_id, PlanItem.scheduled_date, PlanItem.id,
    )
    yield from connection.execute(query)


def _utc(value):
    # SQLite stores a booking's local wall time without its offset.
    if value.tzinfo is None:
        value = value.replace(tzinfo=BOOKING_TIMEZONE)
    return value.astimezone(timezone.utc)


def _booking_rows(connection):
    query = select(
        EquipmentBooking.equipment_id, Equipment.equipment_type,
        EquipmentBooking.starts_at, EquipmentBooking.ends_at, Equipment.condition,
    ).join(Equipment, EquipmentBooking.equipment_id == Equipment.id).order_by(
        EquipmentBooking.equipment_id, EquipmentBooking.starts_at, EquipmentBooking.id,
    )
    for equipment_id, kind, start, end, condition in connection.execute(query):
        starts_at = _utc(start)
        duration_hours = (_utc(end) - starts_at).total_seconds() / 3600
        yield equipment_id, kind, starts_at.isoformat(), duration_hours, condition


def export_csv(out, salt):
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as staging, db.engine.connect() as connection:
        if connection.dialect.name == "postgresql":
            connection.execution_options(isolation_level="REPEATABLE READ")
        connection.execution_options(yield_per=1000)
        files = (
            ("plans.csv", PLAN_COLUMNS, _plan_rows(connection, salt.encode("utf-8"))),
            ("sessions.csv", SESSION_COLUMNS, _session_rows(connection)),
            ("bookings.csv", BOOKING_COLUMNS, _booking_rows(connection)),
        )
        for name, columns, rows in files:
            with (Path(staging) / name).open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream, delimiter=",")
                writer.writerow(columns)
                writer.writerows(rows)
        for name, _, _ in files:
            (Path(staging) / name).replace(out / name)
