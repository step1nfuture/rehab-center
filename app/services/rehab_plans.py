from datetime import datetime, time, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, load_only

from app import db
from app.models import EquipmentBooking, Patient, PlanItem, ProgressRecord, RehabPlan, RehabRequest
from app.services.audit import record_event


OPEN_PLAN_STATUSES = frozenset({"draft", "active"})


class LegacyBookingConflict(Exception):
    pass


def assigned_request(request_id, therapist_id, *, lock=False):
    query = select(RehabRequest).where(
        RehabRequest.id == request_id, RehabRequest.assigned_therapist_id == therapist_id,
    ).options(load_only(RehabRequest.id, RehabRequest.patient_id, RehabRequest.status, raiseload=True))
    if lock:
        query = query.with_for_update()
    return db.session.scalar(query)


def plan_for_request(request_id):
    return db.session.scalar(select(RehabPlan.id).where(RehabPlan.request_id == request_id))


def create_draft(application, therapist_id, *, start_date, end_date, goal):
    request_id = application.id
    plan = RehabPlan(
        request_id=request_id, patient_id=application.patient_id,
        rehabilitologist_id=therapist_id, start_date=start_date, end_date=end_date, goal=goal,
    )
    application.status = "in_progress"
    db.session.add(plan)
    try:
        db.session.flush()
        plan_id = plan.id
        record_event("rehab_plan.created", actor_id=therapist_id, target_type="rehab_plan", target_id=plan_id)
        record_event("rehab_request.started", actor_id=therapist_id,
                     target_type="rehab_request", target_id=request_id)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        plan_id = plan_for_request(request_id)
        if plan_id is None:
            raise
    return plan_id


def editable_plan(plan_id, therapist_id, *, lock=False):
    query = select(RehabPlan).join(RehabPlan.rehab_request).where(
        RehabPlan.id == plan_id, RehabPlan.rehabilitologist_id == therapist_id,
        RehabRequest.assigned_therapist_id == therapist_id,
        RehabPlan.patient_id == RehabRequest.patient_id,
    )
    if lock:
        query = query.with_for_update(of=(RehabPlan, RehabRequest))
    return db.session.scalar(query)


def patient_plan_scope(user_id):
    return (RehabPlan.status != "draft") & RehabPlan.patient.has(Patient.user_id == user_id)


def plan_items(plan_id):
    return select(PlanItem).where(PlanItem.plan_id == plan_id)


def dates_fit_items(plan_id, start_date, end_date):
    outside_period = plan_items(plan_id).where(
        (PlanItem.scheduled_date < start_date) | (PlanItem.scheduled_date > end_date)
    )
    return not db.session.scalar(select(outside_period.exists()))


def update_plan(plan, therapist_id, *, start_date, end_date, goal):
    plan.start_date = start_date
    plan.end_date = end_date
    plan.goal = goal
    record_event("rehab_plan.updated", actor_id=therapist_id, target_type="rehab_plan", target_id=plan.id)
    db.session.commit()


def cancel_item_bookings(item, actor_id, *, detach=False):
    tz = timezone(timedelta(hours=3))
    start = datetime.combine(item.scheduled_date, time.min, tz)
    legacy = (EquipmentBooking.plan_item_id.is_(None)) & (EquipmentBooking.patient_id == item.plan.patient_id) & (EquipmentBooking.equipment_id == item.equipment_id) & (EquipmentBooking.starts_at >= start) & (EquipmentBooking.starts_at < start + timedelta(days=1))
    rows = db.session.scalars(select(EquipmentBooking).where(or_(EquipmentBooking.plan_item_id == item.id, legacy)).with_for_update()).all()
    for booking in rows:
        begins = booking.starts_at.astimezone(tz) if booking.starts_at.tzinfo else booking.starts_at.replace(tzinfo=tz)
        if begins > datetime.now(tz):
            if booking.plan_item_id is None:
                raise LegacyBookingConflict("Есть старая бронь без однозначной связи с назначением. Сначала отмените её в списке бронирований владельца.")
            record_event("equipment_booking.cancelled", actor_id=actor_id, target_type="equipment_booking", target_id=booking.id)
            db.session.delete(booking)
        elif detach:
            booking.plan_item_id = None


def save_item(plan, item, therapist_id, *, title, kind, scheduled_date, duration_minutes, equipment_id):
    action = "plan_item.updated"
    if item is None:
        item = PlanItem(plan_id=plan.id)
        db.session.add(item)
        action = "plan_item.created"
    elif (item.scheduled_date, item.duration_minutes, item.equipment_id) != (scheduled_date, duration_minutes, equipment_id):
        cancel_item_bookings(item, therapist_id, detach=True)
    item.title = title
    item.kind = kind
    item.scheduled_date = scheduled_date
    item.duration_minutes = duration_minutes
    item.equipment_id = equipment_id
    db.session.flush()
    record_event(action, actor_id=therapist_id, target_type="plan_item", target_id=item.id)
    db.session.commit()


def delete_item(item, therapist_id):
    cancel_item_bookings(item, therapist_id, detach=True)
    db.session.flush()
    record_event("plan_item.deleted", actor_id=therapist_id, target_type="plan_item", target_id=item.id)
    db.session.delete(item)
    db.session.commit()


def plan_progress(plan_id, *, include_comments):
    query = select(ProgressRecord).where(ProgressRecord.plan_id == plan_id).order_by(
        ProgressRecord.recorded_at, ProgressRecord.id,
    )
    if not include_comments:
        query = query.options(defer(ProgressRecord.comment, raiseload=True))
    return db.session.scalars(query).all()


def publish_plan(plan, therapist_id):
    plan.status = "active"
    record_event("rehab_plan.activated", actor_id=therapist_id, target_type="rehab_plan", target_id=plan.id)
    db.session.commit()


def complete_item(plan, item, patient_user_id):
    cancel_item_bookings(item, patient_user_id)
    item.status = "completed"
    record_event("plan_item.completed", actor_id=patient_user_id, target_type="plan_item", target_id=item.id)
    db.session.commit()


def add_progress(plan, therapist_id, *, metrics, comment):
    progress = ProgressRecord(plan_id=plan.id, metrics=metrics, comment=comment)
    db.session.add(progress)
    db.session.flush()
    record_event("progress_record.created", actor_id=therapist_id,
                 target_type="progress_record", target_id=progress.id)
    db.session.commit()


def set_item_status(item, actor_id, status):
    cancel_item_bookings(item, actor_id)
    item.status = status
    record_event(f"plan_item.{status}", actor_id=actor_id, target_type="plan_item", target_id=item.id)
    db.session.commit()


def cancel_plan(plan, actor_id):
    for item in db.session.scalars(plan_items(plan.id).where(PlanItem.status == "scheduled")):
        cancel_item_bookings(item, actor_id)
        item.status = "cancelled"
        record_event("plan_item.cancelled", actor_id=actor_id, target_type="plan_item", target_id=item.id)
    plan.status = "cancelled"
    plan.rehab_request.status = "cancelled"
    record_event("rehab_plan.cancelled", actor_id=actor_id, target_type="rehab_plan", target_id=plan.id)
    record_event("rehab_request.cancelled", actor_id=actor_id, target_type="rehab_request", target_id=plan.request_id)
    db.session.commit()


def complete_plan(plan, therapist_id):
    application = db.session.get(
        RehabRequest, plan.request_id, options=[load_only(RehabRequest.status, raiseload=True)],
    )
    plan.status = "completed"
    if application.status == "in_progress":
        application.status = "completed"
        record_event("rehab_request.completed", actor_id=therapist_id,
                     target_type="rehab_request", target_id=application.id)
    record_event("rehab_plan.completed", actor_id=therapist_id, target_type="rehab_plan", target_id=plan.id)
    db.session.commit()
