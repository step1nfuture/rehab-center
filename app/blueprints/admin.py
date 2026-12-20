from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from sqlalchemy import func, select
from sqlalchemy.orm import defer, joinedload
from wtforms import DateField, PasswordField, SelectField, StringField
from wtforms.validators import DataRequired, EqualTo, InputRequired, Length, Optional, Regexp, ValidationError

from app import db
from app.models import Equipment, Patient, RehabPlan, RehabRequest, Role, User
from app.services.access import role_required
from app.services.accounts import (
    ROLE_LABELS, AccountChangeError, AdministratorRequired, accounts, change_active_status,
    change_role, lock_account_for_admin, reset_password,
)
from app.services.credentials import password_complexity_error
from app.services.audit import audit_actions, audit_entries, display_audit_time, record_denial, record_event
from app.services.rehab_requests import REQUEST_STATUS_LABELS, active_therapists, request_list

bp = Blueprint("admin", __name__, url_prefix="/admin")


class AssignmentForm(FlaskForm):
    therapist_id = SelectField("Реабилитолог", coerce=int, validators=[InputRequired()])


class TherapistNameForm(FlaskForm):
    therapist_name = StringField("ФИО врача", filters=[lambda v: " ".join((v or "").split())],
                                 validators=[DataRequired(), Length(max=150),
                                             Regexp(r"\A[^\W\d_]+(?:[ ’'\-][^\W\d_]+)+\Z")])


class AccountStatusForm(FlaskForm):
    pass


class PasswordResetForm(FlaskForm):
    password = PasswordField("Новый пароль", validators=[DataRequired()])
    password_repeat = PasswordField("Повторите пароль", validators=[DataRequired(), EqualTo("password", message="Пароли должны совпадать.")])

    def validate_password(self, field):
        error = password_complexity_error(field.data)
        if error:
            raise ValidationError(error)


class AccountRoleForm(FlaskForm):
    role = SelectField("Роль", validators=[InputRequired()])

    def __init__(self):
        super().__init__()
        self.role.choices = list(ROLE_LABELS.items())


class AuditFilterForm(FlaskForm):
    action = SelectField("Тип события", default="")
    date_from = DateField("Дата с", validators=[Optional()])
    date_to = DateField("Дата по", validators=[Optional()])

    def validate_date_to(self, field):
        if self.date_from.data and field.data and field.data < self.date_from.data:
            raise ValidationError("Дата окончания должна быть не раньше даты начала.")


@bp.get("/")
@role_required("admin")
def dashboard():
    counts = {
        "patients": db.session.scalar(select(func.count()).select_from(Patient)),
        "requests": db.session.scalar(select(func.count()).select_from(RehabRequest).where(RehabRequest.status == "submitted")),
        "plans": db.session.scalar(select(func.count()).select_from(RehabPlan).where(RehabPlan.status == "active")),
        "equipment": db.session.scalar(select(func.count()).select_from(Equipment).where(Equipment.condition == "available")),
    }
    return render_template("admin/dashboard.html", counts=counts)


@bp.get("/users")
@role_required("admin")
def users():
    search = request.args.get("q", "").strip()[:150]
    query = accounts()
    if search:
        query = query.where(User.username.icontains(search, autoescape=True))
    page = db.paginate(query, page=max(1, request.args.get("page", 1, type=int)), per_page=30, error_out=False)
    rows = db.session.execute(query.limit(page.per_page).offset((page.page - 1) * page.per_page)).all()
    return render_template("admin/users.html", accounts=rows, page=page, filters={"q": search},
                           form=AccountStatusForm(), role_labels=ROLE_LABELS)


def _lock_account_or_404(user_id, actor_id):
    try:
        user = lock_account_for_admin(user_id, actor_id)
    except AdministratorRequired:
        abort(403)
    if user is None:
        record_denial("user", user_id)
        abort(404)
    return user


@bp.post("/users/<int(min=1,max=2147483647):user_id>/name")
@role_required("admin")
def set_therapist_name(user_id):
    form = TherapistNameForm()
    if not form.validate_on_submit():
        flash("Укажите фамилию и имя буквами, не более 150 символов.", "error")
    else:
        user = _lock_account_or_404(user_id, current_user.id)
        if user.role.name != "therapist":
            abort(409, description="ФИО доступно только для реабилитолога.")
        user.therapist_name = form.therapist_name.data
        record_event("user.therapist_name_updated", actor_id=current_user.id,
                     target_type="user", target_id=user.id)
        db.session.commit()
        flash("ФИО врача сохранено.", "success")
    return redirect(url_for("admin.users"), code=303)


@bp.post("/users/<int(min=1,max=2147483647):user_id>/block", defaults={"active": False})
@bp.post("/users/<int(min=1,max=2147483647):user_id>/unblock", defaults={"active": True})
@role_required("admin")
def set_status(user_id, active):
    if not AccountStatusForm().validate_on_submit():
        abort(400)
    actor_id = current_user.id
    user = _lock_account_or_404(user_id, actor_id)
    try:
        changed = change_active_status(user, actor_id, active)
    except AccountChangeError as error:
        record_denial("user", user_id)
        abort(409, description=str(error))
    if changed:
        flash("Учётная запись разблокирована." if active else "Учётная запись заблокирована.", "success")
    return redirect(url_for("admin.users"), code=303)


@bp.post("/users/<int(min=1,max=2147483647):user_id>/role")
@role_required("admin")
def set_role(user_id):
    form = AccountRoleForm()
    if not form.validate_on_submit():
        record_denial("user", user_id)
        abort(400, description="Выберите роль из списка.")
    actor_id = current_user.id
    user = _lock_account_or_404(user_id, actor_id)
    try:
        changed = change_role(user, actor_id, form.role.data)
    except AccountChangeError as error:
        record_denial("user", user_id)
        abort(409, description=str(error))
    if changed and user_id == actor_id:
        return redirect(url_for("auth.login"), code=303)
    if changed:
        flash("Роль обновлена. Активные сессии пользователя отозваны.", "success")
    return redirect(url_for("admin.users"), code=303)


@bp.route("/users/<int(min=1,max=2147483647):user_id>/reset-password", methods=["GET", "POST"])
@role_required("admin")
def password_reset(user_id):
    actor_id = current_user.id
    if user_id == actor_id:
        abort(409, description="Сброс собственного пароля через эту форму запрещён.")
    user = _lock_account_or_404(user_id, actor_id)
    form = PasswordResetForm()
    if form.validate_on_submit():
        reset_password(user, actor_id, form.password.data)
        flash("Пароль изменён, прежние сеансы пользователя отозваны.", "success")
        return redirect(url_for("admin.users"), code=303)
    return render_template("admin/password_reset.html", form=form, user=user)


@bp.get("/audit")
@role_required("admin")
def audit_log():
    form = AuditFilterForm(request.args, meta={"csrf": False})
    form.action.choices = [("", "Все события")] + [(value, value) for value in db.session.scalars(audit_actions())]
    page, filters = None, {}
    if form.validate():
        filters = {
            name: request.args.get(name) for name in ("action", "date_from", "date_to") if request.args.get(name)
        }
        query = audit_entries(action=form.action.data, date_from=form.date_from.data, date_to=form.date_to.data)
        page = db.paginate(query, page=request.args.get("page", 1, type=int), per_page=20, error_out=False)
    return render_template("admin/audit.html", form=form, page=page, filters=filters,
                           display_time=display_audit_time)


def _assignment_form():
    therapists = db.session.scalars(active_therapists().order_by(User.username)).all()
    form = AssignmentForm()
    form.therapist_id.choices = [
        (t.id, f"{t.specialist_name} ({t.username})" if t.specialist_name else t.username)
        for t in therapists
    ]
    return form


@bp.get("/requests")
@role_required("admin")
def requests():
    status = request.args.get("status", "")
    query = request_list().options(
        defer(RehabRequest.reason, raiseload=True),
        joinedload(RehabRequest.patient).load_only(Patient.full_name, raiseload=True),
        joinedload(RehabRequest.therapist).load_only(User.username, User.therapist_name, User.is_active)
        .joinedload(User.role).load_only(Role.name),
    )
    if status in REQUEST_STATUS_LABELS:
        query = query.where(RehabRequest.status == status)
    page = db.paginate(query, page=max(1, request.args.get("page", 1, type=int)), per_page=30, error_out=False)
    return render_template(
        "admin/requests.html", form=_assignment_form(), applications=page.items,
        status_labels=REQUEST_STATUS_LABELS, page=page, filters={"status": status},
    )


@bp.post("/requests/<int(min=1,max=2147483647):request_id>/assign")
@role_required("admin")
def assign_request(request_id):
    if db.session.get(RehabRequest, request_id, options=[defer(RehabRequest.reason, raiseload=True)]) is None:
        abort(404)
    form = _assignment_form()
    if not form.validate_on_submit():
        flash("Выберите активного реабилитолога из списка.", "error")
        return redirect(url_for("admin.requests"), code=303)

    therapist = db.session.scalar(
        active_therapists().where(User.id == form.therapist_id.data).with_for_update(of=User)
    )
    if therapist is None:
        flash("Реабилитолог больше недоступен. Выберите другого.", "error")
        return redirect(url_for("admin.requests"), code=303)

    application = db.session.scalar(select(RehabRequest).where(RehabRequest.id == request_id)
                                    .options(defer(RehabRequest.reason, raiseload=True)).with_for_update())
    old = application.therapist
    initial = application.status == "submitted" and old is None
    replacement = application.status in {"assigned", "in_progress"} and old is not None and (
        not old.is_active or old.role.name != "therapist")
    if not (initial or replacement):
        flash("Эту заявку уже обработали. Обновите список.", "error")
        return redirect(url_for("admin.requests"), code=303)

    application.assigned_therapist_id = therapist.id
    if initial:
        application.status = "assigned"
    else:
        plan = db.session.scalar(select(RehabPlan).where(RehabPlan.request_id == request_id).with_for_update())
        if plan is not None:
            plan.rehabilitologist_id = therapist.id
    record_event("rehab_request.assigned" if initial else "rehab_request.reassigned", actor_id=current_user.id,
                 target_type="rehab_request", target_id=request_id)
    db.session.commit()
    flash("Реабилитолог назначен.", "success")
    return redirect(url_for("admin.requests"), code=303)


@bp.post("/requests/<int(min=1,max=2147483647):request_id>/decline")
@role_required("admin")
def decline_request(request_id):
    if not AccountStatusForm().validate_on_submit():
        abort(400)
    application = db.session.scalar(select(RehabRequest).where(RehabRequest.id == request_id)
                                    .options(defer(RehabRequest.reason, raiseload=True)).with_for_update())
    if application is None:
        abort(404)
    if application.status not in {"submitted", "assigned"} or application.plan is not None:
        abort(409)
    application.status = "declined"
    record_event("rehab_request.declined", actor_id=current_user.id, target_type="rehab_request", target_id=request_id)
    db.session.commit()
    return redirect(url_for("admin.requests"), code=303)
