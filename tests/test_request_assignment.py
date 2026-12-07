import re
from datetime import date

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import AuditLog, RehabRequest, Role, User
from app.services.auth import register_patient


PASSWORD = "Example-password1!"
REASON = "Синтетическая причина обращения"


def _csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def _login(app, username):
    client = app.test_client()
    token = _csrf(client.get("/auth/login"))
    assert client.post("/auth/login", data={
        "username": username, "password": PASSWORD, "csrf_token": token,
    }).location == "/auth/account"
    return client


def test_admin_assigns_only_an_active_therapist_and_each_role_sees_its_data():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
        assert register_patient("patient", PASSWORD, "Тестовый пациент", date(1990, 1, 1))
    runner = app.test_cli_runner()
    for role in ("admin", "therapist"):
        result = runner.invoke(args=["create-staff", role, role], input=f"{PASSWORD}\n{PASSWORD}\n")
        assert result.exit_code == 0, result.output
        assert PASSWORD not in result.output
    assert runner.invoke(args=["create-staff", "admin", "patient"]).exit_code == 1
    with app.app_context():
        therapist_role = db.session.scalar(select(Role).where(Role.name == "therapist"))
        password_hash = bcrypt.generate_password_hash(PASSWORD).decode()
        therapist = db.session.scalar(select(User).where(User.username == "therapist"))
        admin = db.session.scalar(select(User).where(User.username == "admin"))
        other = User(username="other", role=therapist_role, password_hash=password_hash)
        inactive = User(username="inactive", role=therapist_role, password_hash=password_hash, is_active=False)
        db.session.add_all([other, inactive])
        db.session.flush()
        therapist_id, other_id, inactive_id, admin_id = therapist.id, other.id, inactive.id, admin.id
        db.session.commit()

    patient = _login(app, "patient")
    patient_url = "/patients/requests"
    assert patient.post(patient_url, data={
        "reason": REASON, "csrf_token": _csrf(patient.get(patient_url)),
    }).status_code == 302
    with app.app_context():
        request_id = db.session.execute(select(RehabRequest.id)).scalar_one()

    admin = _login(app, "admin")
    queue_url = "/admin/requests"
    assignment_url = f"{queue_url}/{request_id}/assign"
    queue = admin.get(queue_url)
    page = queue.get_data(as_text=True)
    assert REASON not in page and "Тестовый пациент" in page and "inactive" not in page
    assert '/admin/requests' in admin.get("/auth/account").get_data(as_text=True)
    assert patient.get(queue_url).status_code == 403
    assert admin.post(assignment_url, data={"therapist_id": therapist_id}).status_code == 400
    patient_token = _csrf(patient.get(patient_url))
    assert patient.post(assignment_url, data={
        "therapist_id": therapist_id, "csrf_token": patient_token,
    }).status_code == 403

    token = _csrf(queue)
    for rejected_id in (inactive_id, admin_id, 999999):
        response = admin.post(assignment_url, data={"therapist_id": rejected_id, "csrf_token": token})
        assert response.status_code == 303
    with app.app_context():
        assert db.session.get(RehabRequest, request_id).status == "submitted"
    assert admin.post(assignment_url, data={"therapist_id": therapist_id, "csrf_token": token}).status_code == 303
    assert admin.post(assignment_url, data={"therapist_id": other_id, "csrf_token": token}).status_code == 303

    assert "Назначен реабилитолог" in patient.get(patient_url).get_data(as_text=True)
    staff_url = "/plans/requests"
    assert REASON in _login(app, "therapist").get(staff_url).get_data(as_text=True)
    assert REASON not in _login(app, "other").get(staff_url).get_data(as_text=True)
    assert admin.get(staff_url).status_code == 403

    with app.app_context():
        request = db.session.get(RehabRequest, request_id)
        assert request.status == "assigned" and request.therapist_id == therapist_id
        audit = db.session.execute(select(AuditLog).where(
            AuditLog.action == "rehab_request.assigned",
        )).scalar_one()
        assert audit.actor_id == admin_id and audit.target_id == request_id and audit.succeeded
