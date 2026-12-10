from flask import Blueprint, abort, flash, redirect, render_template, url_for
from flask_login import current_user, login_required
from flask_wtf import FlaskForm
from sqlalchemy import select
from wtforms import TextAreaField
from wtforms.validators import DataRequired, Length

from app import db
from app.models import Patient, RehabRequest
from app.services.audit import record_event
from app.services.rehab_requests import REQUEST_STATUS_LABELS, request_list

bp = Blueprint("patients", __name__, url_prefix="/patients")

def _strip(value):
    return value.strip() if value is not None else None


class RehabRequestForm(FlaskForm):
    reason = TextAreaField("Причина обращения", filters=[_strip], validators=[
        DataRequired(message="Укажите причину обращения."),
        Length(max=2000, message="Максимум 2000 символов."),
    ])


@bp.route("/requests", methods=["GET", "POST"])
@login_required
def requests():
    if current_user.role.name != "patient":
        abort(403)
    patient_id = db.session.scalar(select(Patient.id).where(Patient.user_id == current_user.id))
    if patient_id is None:
        abort(403)
    form = RehabRequestForm()
    if form.validate_on_submit():
        application = RehabRequest(patient_id=patient_id, reason=form.reason.data)
        db.session.add(application)
        db.session.flush()
        record_event("rehab_request.created", actor_id=current_user.id,
                     target_type="rehab_request", target_id=application.id)
        db.session.commit()
        flash("Заявка подана.", "success")
        return redirect(url_for("patients.requests"))

    applications = db.session.scalars(
        request_list().where(RehabRequest.patient_id == patient_id)
    ).all()
    return render_template(
        "patients/requests.html", form=form, applications=applications, status_labels=REQUEST_STATUS_LABELS,
    )
