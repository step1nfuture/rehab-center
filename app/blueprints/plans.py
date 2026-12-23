import json
import math
import re
from datetime import datetime

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf import FlaskForm
from sqlalchemy import false, select
from sqlalchemy.orm import defer, joinedload
from wtforms import DateField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional, ValidationError

from app import db
from app.models import Equipment, Patient, PlanItem, RehabPlan, RehabRequest
from app.services.access import role_required
from app.services.audit import record_denial, record_event
from app.services.equipment import BOOKING_TIMEZONE
from app.services.rehab_plans import (
    OPEN_PLAN_STATUSES, LegacyBookingConflict, add_progress, assigned_request, complete_item, complete_plan, create_draft,
    dates_fit_items, delete_item, editable_plan, patient_plan_scope, plan_for_request, plan_items,
    plan_progress, publish_plan, save_item, update_plan, cancel_plan, set_item_status,
)
from app.services.rehab_requests import REQUEST_STATUS_LABELS, requests_for_therapist

bp = Blueprint("plans", __name__, url_prefix="/plans")


@bp.errorhandler(LegacyBookingConflict)
def legacy_booking_conflict(error):
    db.session.rollback()
    return render_template("error.html", code=409, message=str(error)), 409

STATUS_LABELS = {
    "draft": "Черновик",
    "active": "Действует",
    "completed": "Завершён",
    "cancelled": "Отменён",
}
ITEM_KINDS = {"exercise": "Упражнение", "procedure": "Процедура"}
MAX_DURATION_MINUTES = 24 * 60
ITEM_STATUSES = {"scheduled": "Запланировано", "completed": "Выполнено", "missed": "Пропущено", "cancelled": "Отменено"}


def _strip(value):
    return value.strip() if value is not None else None


class RehabPlanForm(FlaskForm):
    start_date = DateField("Дата начала", validators=[DataRequired(message="Укажите дату начала.")])
    end_date = DateField("Дата окончания", validators=[DataRequired(message="Укажите дату окончания.")])
    goal = TextAreaField("Цель плана", filters=[_strip], validators=[
        DataRequired(message="Укажите цель плана."), Length(max=2000, message="Максимум 2000 символов."),
    ])

    def validate_end_date(self, field):
        if self.start_date.data is not None and field.data is not None and field.data < self.start_date.data:
            raise ValidationError("Дата окончания должна быть не раньше даты начала.")


class NewRehabPlanForm(RehabPlanForm):
    def __init__(self):
        super().__init__()
        self.today = datetime.now(BOOKING_TIMEZONE).date()
        self.start_date.render_kw = {"min": self.today.isoformat()}

    def validate_start_date(self, field):
        if field.data < self.today:
            raise ValidationError("Дата начала не может быть раньше сегодняшней даты.")


class PlanItemForm(FlaskForm):
    title = StringField("Название", filters=[_strip], validators=[
        DataRequired(message="Укажите название."), Length(max=255, message="Максимум 255 символов."),
    ])
    kind = SelectField("Вид")
    scheduled_date = DateField("Дата", validators=[DataRequired(message="Укажите дату назначения.")])
    duration_minutes = StringField(
        "Длительность, мин", filters=[lambda value: str(value).strip() if value is not None else ""],
        validators=[DataRequired(message="Укажите длительность.")],
        render_kw={"inputmode": "numeric", "aria-describedby": "duration-hint"},
    )
    equipment_id = SelectField("Тренажёр", coerce=int, default=0)

    def __init__(self, plan, **kwargs):
        super().__init__(**kwargs)
        self.plan = plan
        self.kind.choices = list(ITEM_KINDS.items())
        equipment = db.session.execute(select(Equipment.id, Equipment.name, Equipment.inventory_number)
                                       .order_by(Equipment.name, Equipment.inventory_number))
        self.equipment_id.choices = [(0, "Без тренажёра")] + [
            (item.id, f"{item.name} · {item.inventory_number}") for item in equipment
        ]

    def validate_scheduled_date(self, field):
        if field.data < self.plan.start_date or (self.plan.end_date and field.data > self.plan.end_date):
            raise ValidationError("Дата назначения должна входить в срок плана.")

    def validate_duration_minutes(self, field):
        if not re.fullmatch(r"[+-]?[0-9]+", field.data):
            raise ValidationError("Введите целое число минут.")
        digits = field.data.lstrip("+-").lstrip("0")
        if (field.data.startswith("-") or not digits
                or len(digits) > len(str(MAX_DURATION_MINUTES)) or int(digits) > MAX_DURATION_MINUTES):
            raise ValidationError(f"Длительность должна быть от 1 до {MAX_DURATION_MINUTES} минут.")
        field.data = int(digits)


class PlanActionForm(FlaskForm):
    pass


class ProgressForm(FlaskForm):
    metrics = TextAreaField("Показатели в JSON", filters=[_strip], validators=[
        DataRequired(message="Укажите показатели."), Length(max=4000, message="Максимум 4000 символов."),
    ])
    comment = TextAreaField("Комментарий для реабилитолога", filters=[_strip], validators=[
        Optional(), Length(max=2000, message="Максимум 2000 символов."),
    ])

    def validate_metrics(self, field):
        if len(field.data) > 4000:
            return
        try:
            values = json.loads(field.data)
            valid = isinstance(values, dict) and 1 <= len(values) <= 20 and all(
                name.strip() and len(name) <= 80 and type(value) in (int, float) and math.isfinite(value)
                for name, value in values.items()
            )
        except (ValueError, OverflowError, RecursionError):
            valid = False
        if not valid:
            raise ValidationError("Введите от 1 до 20 именованных числовых показателей в виде объекта JSON.")
        field.data = values


def _visible_plans():
    if current_user.role.name == "patient":
        return patient_plan_scope(current_user.id)
    if current_user.role.name == "therapist":
        return RehabPlan.rehabilitologist_id == current_user.id
    return false()


def _plan_list(title, *, applications=None):
    plans = db.session.scalars(
        select(RehabPlan).where(_visible_plans()).order_by(RehabPlan.start_date.desc(), RehabPlan.id.desc())
    ).all()
    return render_template(
        "plans/list.html", title=title, plans=plans, status_labels=STATUS_LABELS,
        applications=applications, request_status_labels=REQUEST_STATUS_LABELS,
    )


def _assigned_request_summaries():
    return db.session.scalars(requests_for_therapist(current_user.id).options(
        defer(RehabRequest.reason, raiseload=True),
        joinedload(RehabRequest.patient).load_only(Patient.full_name, raiseload=True),
        joinedload(RehabRequest.plan).load_only(RehabPlan.id),
    )).all()


@bp.get("/")
@role_required("patient")
def my_plans():
    return _plan_list("Мои планы восстановления")


@bp.get("/workspace")
@role_required("therapist", "admin")
def workspace():
    if current_user.role.name == "admin":
        return render_template("plans/workspace.html")
    return _plan_list("Назначенные планы восстановления", applications=_assigned_request_summaries())


@bp.get("/requests")
@role_required("therapist")
def assigned_requests():
    return render_template(
        "plans/requests.html", applications=_assigned_request_summaries(),
        request_status_labels=REQUEST_STATUS_LABELS,
    )


@bp.get("/requests/<int(min=1,max=2147483647):request_id>")
@role_required("therapist")
def request_detail(request_id):
    application = db.session.scalar(
        requests_for_therapist(current_user.id).where(RehabRequest.id == request_id)
        .options(joinedload(RehabRequest.patient).load_only(Patient.full_name, raiseload=True))
    )
    if application is None:
        record_denial("rehab_request", request_id)
        abort(404)
    page = render_template("plans/request_detail.html", application=application, status_labels=REQUEST_STATUS_LABELS)
    record_event("rehab_request.viewed", actor_id=current_user.id,
                 target_type="rehab_request", target_id=application.id)
    db.session.commit()
    return page


@bp.route("/requests/<int(min=1,max=2147483647):request_id>/create-plan", methods=["GET", "POST"])
@role_required("therapist")
def create_from_request(request_id):
    therapist_id = current_user.id
    application = assigned_request(request_id, therapist_id, lock=request.method == "POST")
    if application is None:
        record_denial("rehab_request", request_id)
        abort(404)
    plan_id = plan_for_request(request_id)
    if plan_id is not None:
        return redirect(url_for("plans.detail", plan_id=plan_id), code=303)
    if application.status != "assigned":
        record_denial("rehab_request", request_id)
        abort(409, description="Заявка должна быть в статусе «Назначен реабилитолог».")

    form = NewRehabPlanForm()
    if form.validate_on_submit():
        plan_id = create_draft(
            application, therapist_id, start_date=form.start_date.data,
            end_date=form.end_date.data, goal=form.goal.data,
        )
        return redirect(url_for("plans.detail", plan_id=plan_id), code=303)
    return render_template("plans/create.html", form=form)


def _editable_plan_or_404(plan_id):
    plan = editable_plan(plan_id, current_user.id, lock=request.method == "POST")
    if plan is None:
        record_denial("rehab_plan", plan_id)
        abort(404)
    _require_open_plan(plan)
    return plan


def _require_open_plan(plan):
    if plan.status not in OPEN_PLAN_STATUSES:
        record_denial("rehab_plan", plan.id)
        abort(409, description="Завершённый или отменённый план закрыт для изменений.")


def _item_or_404(plan_id, item_id):
    item = db.session.scalar(plan_items(plan_id).where(PlanItem.id == item_id))
    if item is None:
        record_denial("plan_item", item_id)
        abort(404)
    return item


@bp.route("/<int(min=1,max=2147483647):plan_id>/edit", methods=["GET", "POST"])
@role_required("therapist")
def edit(plan_id):
    plan = _editable_plan_or_404(plan_id)
    form = RehabPlanForm(obj=plan)
    if form.validate_on_submit():
        if dates_fit_items(plan_id, form.start_date.data, form.end_date.data):
            update_plan(plan, current_user.id, start_date=form.start_date.data,
                        end_date=form.end_date.data, goal=form.goal.data)
            return redirect(url_for("plans.detail", plan_id=plan_id), code=303)
        form.end_date.errors.append("Срок плана должен включать даты всех назначений.")
    return render_template("plans/create.html", form=form, plan=plan)


@bp.route("/<int(min=1,max=2147483647):plan_id>/items/new", methods=["GET", "POST"])
@bp.route("/<int(min=1,max=2147483647):plan_id>/items/<int(min=1,max=2147483647):item_id>/edit",
          methods=["GET", "POST"])
@role_required("therapist")
def item_form(plan_id, item_id=None):
    plan = _editable_plan_or_404(plan_id)
    item = _item_or_404(plan_id, item_id) if item_id is not None else None
    if item is not None and item.status != "scheduled":
        abort(409, description="Закрытое назначение нельзя изменять.")
    form = PlanItemForm(plan, obj=item)
    if request.method == "GET" and item is not None:
        form.equipment_id.data = item.equipment_id or 0
    if form.validate_on_submit():
        save_item(
            plan, item, current_user.id, title=form.title.data, kind=form.kind.data,
            scheduled_date=form.scheduled_date.data, duration_minutes=form.duration_minutes.data,
            equipment_id=form.equipment_id.data or None,
        )
        return redirect(url_for("plans.detail", plan_id=plan_id), code=303)
    return render_template("plans/item_form.html", form=form, plan_id=plan_id, item_id=item_id,
                           max_duration_minutes=MAX_DURATION_MINUTES)


@bp.post("/<int(min=1,max=2147483647):plan_id>/items/<int(min=1,max=2147483647):item_id>/delete")
@role_required("therapist")
def remove_item(plan_id, item_id):
    _editable_plan_or_404(plan_id)
    item = _item_or_404(plan_id, item_id)
    if item.status != "scheduled":
        abort(409, description="Закрытое назначение нельзя удалить.")
    if not PlanActionForm().validate_on_submit():
        abort(400)
    delete_item(item, current_user.id)
    return redirect(url_for("plans.detail", plan_id=plan_id), code=303)


@bp.post("/<int(min=1,max=2147483647):plan_id>/items/<int(min=1,max=2147483647):item_id>/complete")
@role_required("patient")
def mark_item_complete(plan_id, item_id):
    plan = db.session.scalar(select(RehabPlan).where(
        RehabPlan.id == plan_id, patient_plan_scope(current_user.id),
    ).with_for_update())
    if plan is None:
        record_denial("rehab_plan", plan_id)
        abort(404)
    item = _item_or_404(plan_id, item_id)
    _require_open_plan(plan)
    if not PlanActionForm().validate_on_submit():
        abort(400)
    if item.status != "scheduled":
        record_denial("plan_item", item.id)
        abort(409, description="Отметить выполненным можно только запланированное назначение.")
    if item.scheduled_date > datetime.now(BOOKING_TIMEZONE).date():
        abort(409, description="Нельзя выполнить назначение раньше назначенной даты.")
    complete_item(plan, item, current_user.id)
    return redirect(url_for("plans.detail", plan_id=plan_id), code=303)


@bp.post("/<int(min=1,max=2147483647):plan_id>/publish")
@role_required("therapist")
def publish(plan_id):
    plan = _editable_plan_or_404(plan_id)
    if not PlanActionForm().validate_on_submit():
        abort(400)
    if plan.status != "draft":
        abort(409, description="План уже опубликован.")
    if not db.session.scalar(select(plan_items(plan_id).where(PlanItem.status == "scheduled").exists())):
        abort(409, description="Сначала добавьте назначение.")
    publish_plan(plan, current_user.id)
    return redirect(url_for("plans.detail", plan_id=plan_id), code=303)


def _active_plan(plan_id):
    plan = _editable_plan_or_404(plan_id)
    if plan.status != "active":
        abort(409, description="Сначала опубликуйте план.")
    return plan


@bp.route("/<int(min=1,max=2147483647):plan_id>/progress/new", methods=["GET", "POST"])
@role_required("therapist")
def new_progress(plan_id):
    plan = _active_plan(plan_id)
    form = ProgressForm()
    if form.validate_on_submit():
        add_progress(plan, current_user.id, metrics=form.metrics.data, comment=form.comment.data or None)
        return redirect(url_for("plans.detail", plan_id=plan_id), code=303)
    return render_template("plans/progress_form.html", form=form, plan_id=plan_id)


@bp.post("/<int(min=1,max=2147483647):plan_id>/complete")
@role_required("therapist")
def finish_plan(plan_id):
    plan = _active_plan(plan_id)
    if not PlanActionForm().validate_on_submit():
        abort(400)
    if db.session.scalar(select(plan_items(plan_id).where(PlanItem.status == "scheduled").exists())):
        abort(409, description="Сначала закройте все запланированные назначения.")
    complete_plan(plan, current_user.id)
    return redirect(url_for("plans.detail", plan_id=plan_id), code=303)


@bp.post("/<int(min=1,max=2147483647):plan_id>/cancel")
@role_required("therapist")
def cancel(plan_id):
    plan = _editable_plan_or_404(plan_id)
    if not PlanActionForm().validate_on_submit():
        abort(400)
    cancel_plan(plan, current_user.id)
    return redirect(url_for("plans.detail", plan_id=plan_id), code=303)


@bp.post("/<int(min=1,max=2147483647):plan_id>/items/<int(min=1,max=2147483647):item_id>/status")
@role_required("therapist")
def change_item_status(plan_id, item_id):
    _active_plan(plan_id)
    item = _item_or_404(plan_id, item_id)
    if not PlanActionForm().validate_on_submit():
        abort(400)
    status = request.form.get("status")
    if item.status != "scheduled" or status not in {"missed", "cancelled"}:
        abort(409)
    if status == "missed" and item.scheduled_date > datetime.now(BOOKING_TIMEZONE).date():
        abort(409, description="Дата назначения ещё не наступила.")
    set_item_status(item, current_user.id, status)
    return redirect(url_for("plans.detail", plan_id=plan_id), code=303)


@bp.get("/<int(min=1,max=2147483647):plan_id>")
@login_required
def detail(plan_id):
    plan = db.session.scalar(select(RehabPlan).where(RehabPlan.id == plan_id, _visible_plans()))
    if plan is None:
        record_denial("rehab_plan", plan_id)
        abort(404)
    is_patient = current_user.role.name == "patient"
    assigned_therapist = not is_patient and editable_plan(plan_id, current_user.id) is not None
    is_open = plan.status in OPEN_PLAN_STATUSES
    can_edit = assigned_therapist and is_open
    can_complete_items = is_patient and plan.status == "active"
    progress = plan_progress(plan_id, include_comments=assigned_therapist) if is_patient or assigned_therapist else []
    items = db.session.scalars(plan_items(plan_id)
        .options(joinedload(PlanItem.equipment).load_only(Equipment.name, Equipment.condition))
        .order_by(PlanItem.scheduled_date, PlanItem.id)).all()
    page = render_template(
        "plans/detail.html", plan=plan, status_labels=STATUS_LABELS, items=items,
        item_kinds=ITEM_KINDS, item_statuses=ITEM_STATUSES, can_edit=can_edit,
        can_complete_items=can_complete_items, progress=progress, show_comments=assigned_therapist,
        action_form=PlanActionForm() if can_edit or can_complete_items else None,
        today=datetime.now(BOOKING_TIMEZONE).date(),
    )
    record_event("rehab_plan.viewed", actor_id=current_user.id, target_type="rehab_plan", target_id=plan.id)
    db.session.commit()
    return page
