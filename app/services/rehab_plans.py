from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, load_only

from app import db
from app.models import Patient, PlanItem, ProgressRecord, RehabPlan, RehabRequest
from app.services.audit import record_event


OPEN_PLAN_STATUSES = frozenset({"draft", "active"})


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
    return RehabPlan.patient.has(Patient.user_id == user_id)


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


def save_item(plan, item, therapist_id, *, title, kind, scheduled_date, duration_minutes, equipment_id):
    action = "plan_item.updated"
    if item is None:
        item = PlanItem(plan_id=plan.id)
        db.session.add(item)
        action = "plan_item.created"
    item.title = title
    item.kind = kind
    item.scheduled_date = scheduled_date
    item.duration_minutes = duration_minutes
    item.equipment_id = equipment_id
    db.session.flush()
    record_event(action, actor_id=therapist_id, target_type="plan_item", target_id=item.id)
    db.session.commit()


def delete_item(item, therapist_id):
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


def _activate_draft(plan, actor_id):
    if plan.status == "draft":
        plan.status = "active"
        record_event("rehab_plan.activated", actor_id=actor_id, target_type="rehab_plan", target_id=plan.id)


def complete_item(plan, item, patient_user_id):
    item.status = "completed"
    _activate_draft(plan, patient_user_id)
    record_event("plan_item.completed", actor_id=patient_user_id, target_type="plan_item", target_id=item.id)
    db.session.commit()


def add_progress(plan, therapist_id, *, metrics, comment):
    progress = ProgressRecord(plan_id=plan.id, metrics=metrics, comment=comment)
    db.session.add(progress)
    _activate_draft(plan, therapist_id)
    db.session.flush()
    record_event("progress_record.created", actor_id=therapist_id,
                 target_type="progress_record", target_id=progress.id)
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
