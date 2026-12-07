from flask import Blueprint, abort, flash, redirect, render_template, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from sqlalchemy import update
from sqlalchemy.orm import defer, joinedload
from wtforms import SelectField
from wtforms.validators import InputRequired

from app import db
from app.models import RehabRequest, User
from app.services.access import role_required
from app.services.audit import record_event
from app.services.rehab_requests import REQUEST_STATUS_LABELS, active_therapists, request_list

bp = Blueprint("admin", __name__, url_prefix="/admin")


class AssignmentForm(FlaskForm):
    therapist_id = SelectField("Реабилитолог", coerce=int, validators=[InputRequired()])


def _assignment_form():
    therapists = db.session.scalars(active_therapists().order_by(User.username)).all()
    form = AssignmentForm()
    form.therapist_id.choices = [(therapist.id, therapist.username) for therapist in therapists]
    return form


@bp.get("/requests")
@role_required("admin")
def requests():
    applications = db.session.scalars(request_list().options(
        defer(RehabRequest.reason, raiseload=True),
        joinedload(RehabRequest.patient),
        joinedload(RehabRequest.therapist),
    )).all()
    return render_template(
        "admin/requests.html", form=_assignment_form(), applications=applications,
        status_labels=REQUEST_STATUS_LABELS,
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

    updated = db.session.scalar(
        update(RehabRequest)
        .where(RehabRequest.id == request_id, RehabRequest.status == "submitted",
               RehabRequest.therapist_id.is_(None))
        .values(status="assigned", therapist_id=therapist.id)
        .returning(RehabRequest.id)
    )
    if updated is None:
        flash("Эту заявку уже обработали. Обновите список.", "error")
        return redirect(url_for("admin.requests"), code=303)

    record_event("rehab_request.assigned", actor_id=current_user.id,
                 target_type="rehab_request", target_id=request_id)
    db.session.commit()
    flash("Реабилитолог назначен.", "success")
    return redirect(url_for("admin.requests"), code=303)
