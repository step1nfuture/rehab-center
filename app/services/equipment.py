from datetime import datetime, time, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import Equipment, EquipmentBooking, Patient, PlanItem, RehabPlan, RehabRequest
from app.services.audit import record_event
from app.services.rehab_plans import patient_plan_scope


EQUIPMENT_STATES = {
    "available": "Доступен",
    "maintenance": "На обслуживании",
    "out_of_service": "Неисправен",
}
BOOKING_TIMEZONE = timezone(timedelta(hours=3))


class BookingUnavailable(Exception):
    pass


class BookingConflict(Exception):
    pass


class BookingDateMismatch(Exception):
    pass


def eligible_items(equipment_id, user):
    query = select(PlanItem.id, PlanItem.title, PlanItem.scheduled_date, PlanItem.duration_minutes,
                   RehabPlan.patient_id, Patient.full_name).join(
        PlanItem.plan,
    ).join(RehabPlan.patient).where(
        PlanItem.equipment_id == equipment_id, PlanItem.status == "scheduled",
        RehabPlan.status == "active",
    )
    if user.role.name == "patient":
        return query.where(patient_plan_scope(user.id))
    return query.join(RehabPlan.rehab_request).where(
        RehabPlan.rehabilitologist_id == user.id, RehabRequest.assigned_therapist_id == user.id,
        RehabPlan.patient_id == RehabRequest.patient_id,
    )


def _constraint(error):
    return getattr(getattr(error.orig, "diag", None), "constraint_name", None)


def save_equipment(equipment, actor_id, **values):
    creating = equipment is None
    if creating:
        equipment = Equipment()
        db.session.add(equipment)
    previous_condition = equipment.condition
    for field, value in values.items():
        setattr(equipment, field, value)
    try:
        db.session.flush()
        equipment_id = equipment.id
        record_event("equipment.created" if creating else "equipment.updated", actor_id=actor_id,
                     target_type="equipment", target_id=equipment_id)
        if not creating and previous_condition != equipment.condition:
            record_event("equipment.condition_changed", actor_id=actor_id,
                         target_type="equipment", target_id=equipment_id)
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        if (_constraint(error) == "uq_equipment_inventory_number"
                or "UNIQUE constraint failed: equipment.inventory_number" in str(error.orig)):
            return None
        raise
    return equipment_id


def day_intervals(day, reservations):
    """Split a Moscow day into free and occupied half-open intervals."""
    midnight = datetime.combine(day, time.min, BOOKING_TIMEZONE)
    limit = midnight + timedelta(days=1)
    cursor = midnight
    result = []
    for start, end in sorted(reservations):
        # SQLite returns the local wall time without tzinfo.
        start = start.astimezone(BOOKING_TIMEZONE) if start.tzinfo else start.replace(tzinfo=BOOKING_TIMEZONE)
        end = end.astimezone(BOOKING_TIMEZONE) if end.tzinfo else end.replace(tzinfo=BOOKING_TIMEZONE)
        if end <= cursor or start >= limit:
            continue
        if start > cursor:
            result.append((cursor, start, False))
        elif result and result[-1][2]:
            start = result.pop()[0]
        cursor = min(end, limit)
        result.append((max(midnight, start), cursor, True))
    if cursor < limit:
        result.append((cursor, limit, False))
    return result


def working_hours(day):
    return (8, 20) if day.weekday() < 5 else (9, 15) if day.weekday() == 5 else None


def booking_schedule(equipment_id, day, duration, patient_id=None):
    start = datetime.combine(day, time.min, BOOKING_TIMEZONE)
    end = start + timedelta(days=1)
    reservations = db.session.execute(select(EquipmentBooking.starts_at, EquipmentBooking.ends_at).where(
        EquipmentBooking.equipment_id == equipment_id,
        EquipmentBooking.starts_at < end, EquipmentBooking.ends_at > start,
    )).all()
    intervals = day_intervals(day, reservations)
    # Suggested times use the same opening hours as the Contacts page.
    hours = working_hours(day)
    suggestions = []
    if hours:
        opening, closing = (start.replace(hour=h) for h in hours)
        now = datetime.now(BOOKING_TIMEZONE)
        length = timedelta(minutes=duration)
        patient_reservations = db.session.execute(select(EquipmentBooking.starts_at, EquipmentBooking.ends_at).where(
            EquipmentBooking.patient_id == patient_id,
            EquipmentBooking.starts_at < end, EquipmentBooking.ends_at > start,
        )).all() if patient_id is not None else []
        for left, right, busy in day_intervals(day, [*reservations, *patient_reservations]):
            if busy:
                continue
            slot = max(left, opening)
            if slot < now:
                slot = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
                slot += timedelta(minutes=(-slot.minute) % 30)
            while slot + length <= min(right, closing):
                suggestions.append((slot, slot + length))
                slot += timedelta(minutes=30)
    return dict(day=day, intervals=intervals, suggestions=suggestions, duration=duration,
                hours=f"{hours[0]:02d}:00–{hours[1]:02d}:00" if hours else "выходной")


def create_booking(equipment_id, item_id, user, starts_at, ends_at):
    assignment = db.session.execute(eligible_items(equipment_id, user).where(PlanItem.id == item_id)
                                    .with_for_update(of=(RehabPlan, PlanItem))).one_or_none()
    if assignment is None:
        raise BookingUnavailable("Назначение больше недоступно для бронирования.")
    equipment = db.session.scalar(select(Equipment).where(Equipment.id == equipment_id).with_for_update())
    if equipment is None or equipment.condition != "available":
        raise BookingUnavailable("Тренажёр сейчас недоступен для бронирования.")

    next_midnight = ends_at.time() == time.min and ends_at.date() - assignment.scheduled_date == timedelta(days=1)
    if starts_at.date() != assignment.scheduled_date or (ends_at.date() != starts_at.date() and not next_midnight):
        raise BookingDateMismatch("Интервал должен попадать на дату назначения.")
    starts_at = starts_at.replace(tzinfo=BOOKING_TIMEZONE)
    ends_at = ends_at.replace(tzinfo=BOOKING_TIMEZONE)
    hours = working_hours(assignment.scheduled_date)
    if starts_at <= datetime.now(BOOKING_TIMEZONE):
        raise BookingDateMismatch("Нельзя бронировать прошедшее время.")
    if not hours or starts_at < datetime.combine(assignment.scheduled_date, time(hours[0]), BOOKING_TIMEZONE) or ends_at > datetime.combine(assignment.scheduled_date, time(hours[1]), BOOKING_TIMEZONE):
        raise BookingDateMismatch("Выберите интервал в часы работы центра.")
    if ends_at - starts_at != timedelta(minutes=assignment.duration_minutes):
        raise BookingDateMismatch("Длительность брони должна соответствовать назначению.")
    db.session.scalar(select(Patient.id).where(Patient.id == assignment.patient_id).with_for_update())
    day_start = datetime.combine(assignment.scheduled_date, time.min, BOOKING_TIMEZONE)
    duplicate = select(EquipmentBooking.id).where(or_(
        EquipmentBooking.plan_item_id == item_id,
        (EquipmentBooking.plan_item_id.is_(None)) & (EquipmentBooking.patient_id == assignment.patient_id) &
        (EquipmentBooking.equipment_id == equipment_id) & (EquipmentBooking.starts_at >= day_start) &
        (EquipmentBooking.starts_at < day_start + timedelta(days=1)),
    ))
    if db.session.scalar(select(duplicate.exists())):
        raise BookingConflict("Для этого назначения уже есть бронь.")
    booking = EquipmentBooking(
        plan_item_id=item_id,
        equipment_id=equipment_id, patient_id=assignment.patient_id, booked_by_id=user.id,
        starts_at=starts_at.replace(tzinfo=BOOKING_TIMEZONE), ends_at=ends_at.replace(tzinfo=BOOKING_TIMEZONE),
    )
    # The equipment row is locked above. PostgreSQL also enforces exclusion at insert.
    overlap = select(EquipmentBooking.id).where(
        EquipmentBooking.equipment_id == equipment_id,
        EquipmentBooking.starts_at < booking.ends_at, EquipmentBooking.ends_at > booking.starts_at,
    )
    if db.session.scalar(select(overlap.exists())):
        raise BookingConflict("Тренажёр уже забронирован на это время. Выберите другой интервал.")
    patient_overlap = select(EquipmentBooking.id).where(
        EquipmentBooking.patient_id == assignment.patient_id,
        EquipmentBooking.starts_at < booking.ends_at, EquipmentBooking.ends_at > booking.starts_at,
    )
    if db.session.scalar(select(patient_overlap.exists())):
        raise BookingConflict("У пациента уже есть занятие в это время.")
    db.session.add(booking)
    try:
        db.session.flush()
        record_event("equipment_booking.created", actor_id=user.id,
                     target_type="equipment_booking", target_id=booking.id)
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        if _constraint(error) in {"ex_equipment_bookings_patient_overlap", "uq_equipment_bookings_plan_item_id"} or "equipment_bookings.plan_item_id" in str(error.orig):
            raise BookingConflict("У пациента уже есть бронь для этого назначения или времени.") from error
        if _constraint(error) == "ex_equipment_bookings_overlap":
            raise BookingConflict("Тренажёр уже забронирован на это время. Выберите другой интервал.") from error
        raise


def own_bookings(user_id):
    return select(EquipmentBooking).where(EquipmentBooking.booked_by_id == user_id)


def cancel_booking(booking, user_id):
    record_event("equipment_booking.cancelled", actor_id=user_id,
                 target_type="equipment_booking", target_id=booking.id)
    db.session.delete(booking)
    db.session.commit()


def display_booking_time(value):
    local = value.astimezone(BOOKING_TIMEZONE) if value.tzinfo else value
    return local.strftime("%d.%m.%Y %H:%M")
