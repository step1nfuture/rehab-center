import re
from datetime import date, timedelta

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import AuditLog, Equipment, EquipmentBooking, Patient, PlanItem, RehabPlan, RehabRequest, Role, User


PASSWORD = "Example-password1!"


def _csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def _login(app, username):
    client = app.test_client()
    token = _csrf(client.get("/auth/login"))
    assert client.post("/auth/login", data={
        "username": username, "password": PASSWORD, "csrf_token": token,
    }).location == "/auth/account"
    return client, _csrf(client.get("/auth/account"))


def test_catalog_booking_conflicts_availability_and_owner_access():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
        patient_role = Role(name="patient")
        password_hash = bcrypt.generate_password_hash(PASSWORD).decode()
        staff = User(username="therapist", role=Role(name="therapist"), password_hash=password_hash)
        admin = User(username="admin", role=Role(name="admin"), password_hash=password_hash)
        patients = []
        for username in ("patient", "other-patient"):
            user = User(username=username, role=patient_role, password_hash=password_hash)
            patients.append(Patient(user=user, full_name=username, birth_date=date(1990, 1, 1)))
        db.session.add_all([staff, admin, *patients])
        db.session.commit()

    assert app.test_client().get("/equipment/").status_code == 302
    admin, admin_csrf = _login(app, "admin")
    patient, patient_csrf = _login(app, "patient")
    other, other_csrf = _login(app, "other-patient")
    staff, staff_csrf = _login(app, "therapist")
    equipment_data = {
        "name": "Велотренажёр", "equipment_type": "bike", "inventory_number": "TEST-001",
        "condition": "available", "maintenance_date": "2026-12-01",
    }
    assert patient.get("/equipment/new").status_code == 403
    assert patient.post("/equipment/new", data={**equipment_data, "csrf_token": patient_csrf}).status_code == 403
    created = admin.post("/equipment/new", data={**equipment_data, "csrf_token": admin_csrf})
    assert created.status_code == 303
    url = created.location
    assert "Доступен" in patient.get(url).get_data(as_text=True)
    assert "Велотренажёр" in patient.get("/equipment/").get_data(as_text=True)
    assert "01.12.2026" in admin.get(url).get_data(as_text=True)

    day = date.today() + timedelta(days=(5-date.today().weekday()) % 7 + 7)
    with app.app_context():
        equipment = db.session.execute(select(Equipment)).scalar_one()
        equipment_id = equipment.id
        therapist = db.session.scalar(select(User).where(User.username == "therapist"))
        user = db.session.scalar(select(User).where(User.username == "patient"))
        application = RehabRequest(patient=user.patient, therapist=therapist, reason="Тест", status="in_progress")
        plan = RehabPlan(rehab_request=application, patient=user.patient, rehabilitologist=therapist,
                         goal="Тест", start_date=day, end_date=day)
        item = PlanItem(plan=plan, kind="exercise", title="Тест", scheduled_date=day, duration_minutes=30,
                        equipment=equipment)
        second = PlanItem(plan=plan, kind="exercise", title="Второе назначение", scheduled_date=day,
                          duration_minutes=30, equipment=equipment)
        db.session.add_all([item, second])
        db.session.flush()
        plan_id = plan.id
        item_id, patient_user_id, staff_id = item.id, user.id, therapist.id
        second_id = second.id
        db.session.commit()

    booking_url = f"{url}/book"
    data = {
        "item_id": item_id, "starts_at": f"{day.isoformat()}T10:00", "ends_at": f"{day.isoformat()}T10:30",
        "csrf_token": patient_csrf,
    }
    required = "Требуется назначение врача"
    ready = "Доступно для бронирования"
    for path in (url, "/equipment/"):
        assert required in patient.get(path).text
        assert required not in staff.get(path).text
        assert required not in admin.get(path).text
    assert booking_url not in patient.get(url).text
    assert required in patient.get(booking_url).text
    assert "нет запланированных" in patient.get(booking_url).text
    assert patient.post(booking_url, data=data).status_code == 200
    assert staff.post(f"/plans/{plan_id}/publish", data={"csrf_token": staff_csrf}).status_code == 303
    for path in (url, "/equipment/"):
        assert ready in patient.get(path).text
        assert required in other.get(path).text
    assert booking_url in patient.get(url).text
    assert booking_url not in other.get(url).text
    assert patient.post(booking_url, data={**data, "ends_at": data["starts_at"]}).status_code == 200
    wrong_day = patient.post(booking_url, data={**data, "starts_at": f"{(day-timedelta(days=1)).isoformat()}T10:00"})
    assert "Интервал должен попадать на дату назначения" in wrong_day.get_data(as_text=True)
    assert other.post(booking_url, data={**data, "csrf_token": other_csrf}).status_code == 200
    assert patient.post(booking_url, data=data).location == "/equipment/bookings"
    assert patient.post(booking_url, data=data).status_code == 409
    assert "Длительность" in patient.post(booking_url, data={**data, "ends_at": f"{day.isoformat()}T11:00"}).text
    assert "часы работы" in patient.post(booking_url, data={**data, "starts_at": f"{day.isoformat()}T07:00", "ends_at": f"{day.isoformat()}T07:30"}).text
    schedule = patient.get(booking_url).text
    assert "09:00–15:00" in schedule
    assert "10:00–10:30" in schedule and "Занято" in schedule
    assert "00:00–10:00" in schedule and "10:30–24:00" in schedule
    assert "10:00–10:30" not in other.get(booking_url).text
    overlap = patient.post(booking_url, data={**data, "item_id": second_id, "starts_at": f"{day.isoformat()}T10:15", "ends_at": f"{day.isoformat()}T10:45"})
    assert "10:00–10:30" in overlap.text
    assert overlap.status_code == 409 and "Тренажёр уже забронирован" in overlap.get_data(as_text=True)
    adjacent = staff.post(booking_url, data={
        **data, "item_id": second_id, "starts_at": f"{day.isoformat()}T10:30", "ends_at": f"{day.isoformat()}T11:00",
        "csrf_token": staff_csrf,
    })
    assert adjacent.location == "/equipment/bookings"
    assert "10:00–11:00" in patient.get(booking_url).text

    with app.app_context():
        bookings = db.session.scalars(select(EquipmentBooking).order_by(EquipmentBooking.starts_at)).all()
        patient_booking, staff_booking = bookings
        assert patient_booking.booked_by_id == patient_user_id and staff_booking.booked_by_id == staff_id
        assert patient_booking.ends_at == staff_booking.starts_at
        assert patient_booking.patient_id == staff_booking.patient_id
        patient_booking_id, staff_booking_id = patient_booking.id, staff_booking.id

    cancel_patient = f"/equipment/bookings/{patient_booking_id}/cancel"
    cancel_staff = f"/equipment/bookings/{staff_booking_id}/cancel"
    page = patient.get("/equipment/bookings").get_data(as_text=True)
    assert cancel_patient in page and cancel_staff not in page and f"{day:%d.%m.%Y} 10:00" in page
    assert staff.post(cancel_patient, data={"csrf_token": staff_csrf}).status_code == 404
    assert other.post(cancel_patient, data={"csrf_token": other_csrf}).status_code == 404
    assert patient.post(cancel_patient).status_code == 400
    assert patient.post(cancel_patient, data={"csrf_token": patient_csrf}).location == "/equipment/bookings"

    assert "10:30–11:00" in patient.get(booking_url).text
    assert "00:00–10:30" in patient.get(booking_url).text
    assert admin.post(f"{url}/edit", data={
        **equipment_data, "condition": "maintenance", "csrf_token": admin_csrf,
    }).location == url
    for path in (url, "/equipment/"):
        page = patient.get(path).text
        assert "На обслуживании" in page and ready not in page and required not in page
    blocked = patient.post(booking_url, data=data)
    assert blocked.status_code == 409 and "недоступен для бронирования" in blocked.get_data(as_text=True)

    with app.app_context():
        assert db.session.get(EquipmentBooking, patient_booking_id) is None
        assert db.session.get(EquipmentBooking, staff_booking_id) is not None
        assert db.session.get(Equipment, equipment_id).condition == "maintenance"
        events = db.session.scalars(select(AuditLog).where(AuditLog.succeeded.is_(True))).all()
        audit = {(event.action, event.target_id, event.actor_id) for event in events}
        assert {
            ("equipment_booking.created", patient_booking_id, patient_user_id),
            ("equipment_booking.created", staff_booking_id, staff_id),
            ("equipment_booking.cancelled", patient_booking_id, patient_user_id),
        } <= audit
        assert any(event.action == "equipment.condition_changed" and event.target_id == equipment_id for event in events)


def test_moscow_intervals_clip_merge_and_keep_short_gaps():
    from datetime import datetime, timedelta, timezone
    from app.services.equipment import BOOKING_TIMEZONE, day_intervals

    morning = datetime(2026, 12, 12, tzinfo=BOOKING_TIMEZONE)
    def stamp(minutes):
        return (morning + timedelta(minutes=minutes)).astimezone(timezone.utc)

    intervals = day_intervals(morning.date(), [
        (stamp(600), stamp(630)), (stamp(-10), stamp(20)), (stamp(615), stamp(645)),
        (stamp(646), stamp(1500)),
    ])
    assert intervals == [
        (stamp(0), stamp(20), True), (stamp(20), stamp(600), False),
        (stamp(600), stamp(645), True), (stamp(645), stamp(646), False),
        (stamp(646), stamp(1440), True),
    ]
    assert day_intervals(morning.date(), []) == [(stamp(0), stamp(1440), False)]
