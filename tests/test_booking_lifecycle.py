from datetime import datetime, timedelta
import re

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import Equipment, EquipmentBooking, Patient, PlanItem, RehabPlan, RehabRequest, Role, User
from app.services.equipment import BOOKING_TIMEZONE
PASSWORD = "Example-password1!"


def _login(app, username):
    client = app.test_client()
    def token(response):
        return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.text)[1]
    assert client.post("/auth/login", data={
        "username": username, "password": PASSWORD, "csrf_token": token(client.get("/auth/login")),
    }).location == "/auth/account"
    return client, token(client.get("/auth/account"))


def test_booking_lifecycle_and_reassignment():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    today = datetime.now(BOOKING_TIMEZONE).date()
    day = today + timedelta(days=(7 - today.weekday()) % 7 + 7)
    past = day - timedelta(days=28)
    with app.app_context():
        upgrade()
        hashed = bcrypt.generate_password_hash(PASSWORD).decode()
        doctor_role = Role(name="therapist")
        doctor = User(username="doctor", role=doctor_role, password_hash=hashed)
        replacement = User(username="replacement", role=doctor_role, password_hash=hashed)
        admin = User(username="admin", role=Role(name="admin"), password_hash=hashed)
        patient = Patient(user=User(username="patient", role=Role(name="patient"), password_hash=hashed),
                          full_name="Test Patient", birth_date=today - timedelta(days=10000))
        request = RehabRequest(patient=patient, therapist=doctor, reason="Test", status="in_progress")
        plan = RehabPlan(rehab_request=request, patient=patient, rehabilitologist=doctor, status="active",
                         goal="Test", start_date=past, end_date=day)
        bike = Equipment(name="Bike", equipment_type="bike", inventory_number="B-001")
        treadmill = Equipment(name="Treadmill", equipment_type="treadmill", inventory_number="T-001")
        items = [PlanItem(plan=plan, title=str(i), kind="exercise", equipment=e, duration_minutes=30,
                          scheduled_date=d) for i, (e, d) in enumerate([(bike, day), (treadmill, day), (bike, past)])]
        declined = RehabRequest(patient=patient, reason="Other", status="submitted")
        db.session.add_all([admin, replacement, declined, *items])
        db.session.commit()
        plan_id, request_id, declined_id = plan.id, request.id, declined.id
        bike_id, treadmill_id = bike.id, treadmill.id
        first_id, second_id, past_id = [item.id for item in items]
        doctor_id, replacement_id = doctor.id, replacement.id

    patient, pt = _login(app, "patient")
    doctor, dt = _login(app, "doctor")
    admin, at = _login(app, "admin")
    replacement, rt = _login(app, "replacement")
    url = f"/plans/{plan_id}"

    def book(equipment, item, date, start, end):
        return patient.post(f"/equipment/{equipment}/book", data={
            "item_id": item, "starts_at": f"{date}T{start}", "ends_at": f"{date}T{end}", "csrf_token": pt,
        })

    assert "no-store" in patient.get(url).headers["Cache-Control"]
    assert "Нельзя бронировать" in book(bike_id, past_id, past, "10:00", "10:30").text
    assert patient.post(f"{url}/items/{first_id}/complete", data={"csrf_token": pt}).status_code == 409
    assert doctor.post(f"{url}/complete", data={"csrf_token": dt}).status_code == 409
    assert book(bike_id, first_id, day, "10:00", "10:30").status_code == 303
    assert book(treadmill_id, second_id, day, "10:15", "10:45").status_code == 409
    assert book(treadmill_id, second_id, day, "10:30", "11:00").status_code == 303
    assert doctor.post(f"{url}/items/{first_id}/delete", data={"csrf_token": dt}).status_code == 303
    with app.app_context():
        assert db.session.scalar(select(EquipmentBooking).where(EquipmentBooking.plan_item_id == first_id)) is None
        assert db.session.scalar(select(EquipmentBooking).where(EquipmentBooking.plan_item_id == second_id)) is not None
    assert admin.post(f"/admin/users/{doctor_id}/block", data={"csrf_token": at}).status_code == 303
    assert "Переназначить" in admin.get("/admin/requests").text
    assert admin.post(f"/admin/requests/{request_id}/assign", data={"csrf_token": at, "therapist_id": replacement_id}).status_code == 303
    assert doctor.get(url).status_code == 302
    assert replacement.get(url).status_code == 200
    assert replacement.post(f"{url}/items/{past_id}/status", data={"csrf_token": rt, "status": "missed"}).status_code == 303
    assert replacement.post(f"{url}/cancel", data={"csrf_token": rt}).status_code == 303
    assert admin.post(f"/admin/requests/{declined_id}/decline", data={"csrf_token": at}).status_code == 303
    with app.app_context():
        plan = db.session.get(RehabPlan, plan_id)
        assert plan.status == "cancelled" and plan.rehab_request.status == "cancelled"
        assert plan.rehabilitologist_id == replacement_id and plan.rehab_request.assigned_therapist_id == replacement_id
        assert db.session.get(PlanItem, past_id).status == "missed"
        assert db.session.get(PlanItem, second_id).status == "cancelled"
        assert db.session.scalar(select(EquipmentBooking)) is None
        assert db.session.get(RehabRequest, declined_id).status == "declined"
