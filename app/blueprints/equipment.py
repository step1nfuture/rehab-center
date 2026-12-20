from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf import FlaskForm
from sqlalchemy import select
from sqlalchemy.orm import joinedload
from wtforms import DateField, DateTimeLocalField, SelectField, StringField
from wtforms.validators import DataRequired, InputRequired, Length, Optional, Regexp, ValidationError

from app import db
from app.models import Equipment, EquipmentBooking, PlanItem
from app.services.access import role_required
from app.services.audit import record_denial
from app.services.equipment import (
    EQUIPMENT_STATES, BookingConflict, BookingDateMismatch, BookingUnavailable, cancel_booking,
    booking_schedule, create_booking, display_booking_time, eligible_items, own_bookings, save_equipment,
)

bp = Blueprint("equipment", __name__, url_prefix="/equipment")


def _strip(value):
    return value.strip() if value is not None else None


class EquipmentForm(FlaskForm):
    name = StringField("Название", filters=[_strip], validators=[DataRequired(), Length(max=255)])
    equipment_type = StringField("Тип", filters=[_strip], validators=[DataRequired(), Length(max=100)])
    inventory_number = StringField("Инвентарный номер", filters=[_strip], validators=[DataRequired(), Length(max=64), Regexp(r"\A[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9._/-]*\Z", message="Допустимы буквы, цифры и знаки . _ / -.")])
    condition = SelectField("Состояние", default="available", validators=[InputRequired()])
    maintenance_date = DateField("Дата ТО", validators=[Optional()])

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.condition.choices = list(EQUIPMENT_STATES.items())


class BookingForm(FlaskForm):
    item_id = SelectField("Назначение", coerce=int, validators=[InputRequired()])
    starts_at = DateTimeLocalField("Начало", format="%Y-%m-%dT%H:%M", validators=[DataRequired()])
    ends_at = DateTimeLocalField("Окончание", format="%Y-%m-%dT%H:%M", validators=[DataRequired()])

    def validate_ends_at(self, field):
        if self.starts_at.data is not None and field.data <= self.starts_at.data:
            raise ValidationError("Окончание должно быть позже начала.")


class CancelBookingForm(FlaskForm):
    pass


def _equipment_or_404(equipment_id, *, lock=False):
    query = select(Equipment).where(Equipment.id == equipment_id)
    if lock:
        query = query.with_for_update()
    equipment = db.session.scalar(query)
    if equipment is None:
        record_denial("equipment", equipment_id)
        abort(404)
    return equipment


def _assigned_equipment(equipment_id=None):
    if current_user.role.name != "patient":
        return None
    ids = select(Equipment.id).where(
        Equipment.condition == "available",
        eligible_items(Equipment.id, current_user).correlate(Equipment).exists(),
    )
    if equipment_id is not None:
        ids = ids.where(Equipment.id == equipment_id)
    return set(db.session.scalars(ids))


@bp.get("/")
@login_required
def catalog():
    equipment = db.session.scalars(select(Equipment).order_by(Equipment.name, Equipment.id)).all()
    return render_template("equipment/catalog.html", equipment=equipment, states=EQUIPMENT_STATES,
                           assigned_ids=_assigned_equipment())


@bp.get("/<int(min=1,max=2147483647):equipment_id>")
@login_required
def detail(equipment_id):
    equipment = _equipment_or_404(equipment_id)
    return render_template("equipment/detail.html", equipment=equipment, states=EQUIPMENT_STATES,
                           assigned_ids=_assigned_equipment(equipment_id))


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<int(min=1,max=2147483647):equipment_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def edit(equipment_id=None):
    equipment = _equipment_or_404(equipment_id, lock=request.method == "POST") if equipment_id is not None else None
    form = EquipmentForm(obj=equipment)
    if form.validate_on_submit():
        saved_id = save_equipment(
            equipment, current_user.id, name=form.name.data, equipment_type=form.equipment_type.data,
            inventory_number=form.inventory_number.data, condition=form.condition.data,
            maintenance_date=form.maintenance_date.data,
        )
        if saved_id is not None:
            return redirect(url_for("equipment.detail", equipment_id=saved_id), code=303)
        form.inventory_number.errors.append("Этот инвентарный номер уже используется.")
    return render_template("equipment/edit.html", form=form, equipment_id=equipment_id)


@bp.route("/<int(min=1,max=2147483647):equipment_id>/book", methods=["GET", "POST"])
@role_required("patient", "therapist")
def book(equipment_id):
    equipment = _equipment_or_404(equipment_id)
    if equipment.condition != "available":
        return render_template("equipment/book.html", equipment=equipment, form=None,
                               error="Тренажёр сейчас недоступен для бронирования."), 409
    appointments = db.session.execute(eligible_items(equipment_id, current_user)
                                      .order_by(PlanItem.scheduled_date, PlanItem.id)).all()
    form = BookingForm()
    form.item_id.choices = [
        (item.id, f"{item.scheduled_date:%d.%m.%Y} · {item.title} · {item.full_name}") for item in appointments
    ]
    if request.method == "GET":
        form.item_id.data = request.args.get("item", type=int)
    error, status = None, 200
    if form.validate_on_submit():
        try:
            create_booking(equipment_id, form.item_id.data, current_user, form.starts_at.data, form.ends_at.data)
        except (BookingConflict, BookingUnavailable) as failure:
            error, status = str(failure), 409
        except BookingDateMismatch as failure:
            form.starts_at.errors.append(str(failure))
        else:
            flash("Тренажёр забронирован.", "success")
            return redirect(url_for("equipment.bookings"), code=303)
    schedule = None
    if appointments:
        selected = next((item for item in appointments if item.id == form.item_id.data), appointments[0])
        form.item_id.data = selected.id
        schedule = booking_schedule(equipment_id, selected.scheduled_date, selected.duration_minutes, selected.patient_id)
    return render_template("equipment/book.html", equipment=equipment, form=form, schedule=schedule,
                           error=error), status


@bp.get("/bookings")
@login_required
def bookings():
    records = db.session.scalars(own_bookings(current_user.id).options(
        joinedload(EquipmentBooking.equipment).load_only(Equipment.name),
    ).order_by(EquipmentBooking.starts_at, EquipmentBooking.id)).all()
    return render_template("equipment/bookings.html", bookings=records,
                           form=CancelBookingForm(), display_time=display_booking_time)


@bp.post("/bookings/<int(min=1,max=2147483647):booking_id>/cancel")
@login_required
def cancel(booking_id):
    booking = db.session.scalar(own_bookings(current_user.id).where(
        EquipmentBooking.id == booking_id,
    ).with_for_update())
    if booking is None:
        record_denial("equipment_booking", booking_id)
        abort(404)
    if not CancelBookingForm().validate_on_submit():
        abort(400)
    cancel_booking(booking, current_user.id)
    flash("Бронирование отменено.", "success")
    return redirect(url_for("equipment.bookings"), code=303)
