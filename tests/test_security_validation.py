from datetime import date, timedelta
import re

from cryptography.fernet import Fernet
from sqlalchemy import select, text

from app import bcrypt, create_app, db
from app.models import AuditLog, Patient, Session, User
from app.services.auth import register_patient

PASSWORD = "Example-password1!"
NEW_PASSWORD = "пароль12"


def make_app():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        db.create_all()
    return app


def csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def login(client, username, password=PASSWORD):
    return client.post("/auth/login", data={
        "username": username, "password": password, "csrf_token": csrf(client.get("/auth/login")),
    })


def test_phone_name_and_xss_validation_and_encryption():
    app = make_app()
    client = app.test_client()
    registration = {
        "username": "patient-one", "full_name": "Иванов Иван", "birth_date": "1990-01-01",
        "password": PASSWORD, "password_repeat": PASSWORD, "phone": "+79990000000",
        "csrf_token": csrf(client.get("/auth/register")),
    }
    birth_min = date.fromisoformat(re.search(
        r'<input [^>]*min="([^"]+)"[^>]*name="birth_date"', client.get("/auth/register").text,
    )[1])
    too_old = (birth_min - timedelta(days=1)).isoformat()
    assert "Возраст не должен превышать 150 лет" in client.post(
        "/auth/register", data={**registration, "birth_date": too_old},
    ).text
    registration["birth_date"] = birth_min.isoformat()
    for bad in ({"phone": "95659595956"}, {"phone": "+799900000001"},
                {"phone": "++79990000000"}, {"phone": "123456ABC"}, {"phone": "+123"}, {"full_name": "Иванов 123"},
                {"full_name": "<script>alert(1)</script>"}, {"birth_date": "2099-01-01"},
                {"birth_date": "not-a-date"}):
        page = client.post("/auth/register", data={**registration, **bad})
        assert page.status_code == 200 and b'<script>alert(1)</script>' not in page.data
        assert "Content-Security-Policy" in page.headers
        with app.app_context():
            assert db.session.scalar(select(User.id)) is None
    assert client.post("/auth/register", data=registration).status_code == 302
    with app.app_context():
        patient = db.session.scalar(select(Patient))
        assert patient.birth_date == birth_min
        assert patient.phone == registration["phone"]
        assert db.session.scalar(text("select phone from patients")) != registration["phone"]


def test_audit_role_gate_malformed_routes_password_reset_and_session_revocation():
    app = make_app()
    with app.app_context():
        assert register_patient("patient-one", PASSWORD, "Иванов Иван", date(1990, 1, 1))
        uid = db.session.scalar(select(User.id).where(User.username == "patient-one"))
    assert app.test_cli_runner().invoke(args=["create-admin", "admin-one"], input=f"{PASSWORD}\n{PASSWORD}\n").exit_code == 0
    guest, patient, admin = app.test_client(), app.test_client(), app.test_client()
    assert guest.get("/admin/audit").status_code == 302
    assert login(patient, "patient-one").status_code == 302
    assert login(admin, "admin-one").status_code == 302
    for url in ("/admin/audit", "/admin/users", "/admin/"):
        assert patient.get(url).status_code == 403
    for url in ("/admin//", "/%5Cadmin%5C%5C", "/not-found"):
        response = patient.get(url)
        assert response.status_code == 404 and "Страница не найдена" in response.get_data(as_text=True)
    reset = f"/admin/users/{uid}/reset-password"
    pc = csrf(patient.get("/auth/account"))
    assert patient.get(reset).status_code == 403
    assert patient.post(reset, data={"csrf_token": pc, "password": NEW_PASSWORD, "password_repeat": NEW_PASSWORD}).status_code == 403
    assert admin.get("/admin/audit").status_code == 200
    assert admin.get("/admin/").status_code == 200
    tc = csrf(admin.get(reset))
    assert admin.post(reset, data={"password": NEW_PASSWORD, "password_repeat": NEW_PASSWORD}).status_code == 400
    assert admin.post(reset, data={"csrf_token": tc, "password": "weak", "password_repeat": "weak"}).status_code == 200
    assert admin.post(reset, data={"csrf_token": tc, "password": NEW_PASSWORD, "password_repeat": PASSWORD}).status_code == 200
    assert admin.post(reset, data={"csrf_token": tc, "password": NEW_PASSWORD, "password_repeat": NEW_PASSWORD}).status_code == 303
    assert patient.get("/auth/account").status_code == 302
    assert login(patient, "patient-one").status_code == 200
    assert login(patient, "patient-one", NEW_PASSWORD).status_code == 302
    with app.app_context():
        user = db.session.get(User, uid)
        assert bcrypt.check_password_hash(user.password_hash, NEW_PASSWORD)
        assert not bcrypt.check_password_hash(user.password_hash, PASSWORD)
        assert db.session.scalar(select(Session.id).where(Session.user_id == uid, Session.revoked_at.is_not(None)))
        assert db.session.scalar(select(AuditLog.id).where(AuditLog.action == "user.password_reset", AuditLog.target_id == uid))


def test_registration_phone_formats():
    from app.blueprints.auth import RegistrationForm

    app = make_app()
    for raw in ("9991234567", "89991234567", "79991234567", "+7 (999) 123-45-67", ""):
        with app.test_request_context(method="POST", data={"phone": raw}):
            form = RegistrationForm()
            assert form.phone.validate(form)
            assert form.phone.data == ("+79991234567" if raw else "")
