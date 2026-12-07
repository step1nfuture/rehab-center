from flask import Blueprint, abort, render_template
from flask_login import current_user, login_required
from sqlalchemy import false, select
from sqlalchemy.orm import joinedload

from app import db
from app.models import RehabPlan, RehabRequest
from app.services.access import role_required
from app.services.audit import record_denial
from app.services.rehab_requests import REQUEST_STATUS_LABELS, request_list

bp = Blueprint("plans", __name__, url_prefix="/plans")

STATUS_LABELS = {
    "draft": "Черновик",
    "active": "Действует",
    "completed": "Завершён",
    "cancelled": "Отменён",
}


def _visible_plans():
    if current_user.role.name == "patient" and current_user.patient is not None:
        return RehabPlan.patient_id == current_user.patient.id
    if current_user.role.name == "therapist":
        return RehabPlan.rehabilitologist_id == current_user.id
    return false()


def _plan_list(title):
    plans = db.session.scalars(
        select(RehabPlan).where(_visible_plans()).order_by(RehabPlan.start_date.desc(), RehabPlan.id.desc())
    ).all()
    return render_template("plans/list.html", title=title, plans=plans, status_labels=STATUS_LABELS)


@bp.get("/")
@role_required("patient")
def my_plans():
    return _plan_list("Мои планы восстановления")


@bp.get("/workspace")
@role_required("therapist", "admin")
def workspace():
    if current_user.role.name == "admin":
        return render_template("plans/workspace.html")
    return _plan_list("Назначенные планы восстановления")


@bp.get("/requests")
@role_required("therapist")
def assigned_requests():
    applications = db.session.scalars(
        request_list().where(RehabRequest.therapist_id == current_user.id)
        .options(joinedload(RehabRequest.patient))
    ).all()
    return render_template(
        "plans/requests.html", applications=applications, status_labels=REQUEST_STATUS_LABELS,
    )


@bp.get("/<int(min=1,max=2147483647):plan_id>")
@login_required
def detail(plan_id):
    plan = db.session.scalar(select(RehabPlan).where(RehabPlan.id == plan_id, _visible_plans()))
    if plan is None:
        record_denial("rehab_plan", plan_id)
        abort(404)
    return render_template("plans/detail.html", plan=plan, status_labels=STATUS_LABELS)
