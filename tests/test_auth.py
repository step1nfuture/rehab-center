import re

from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import AuditLog, LoginAttempt, Role, Session, User


def _csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def test_patient_registration_login_and_logout():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-key",
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        db.create_all()

    client = app.test_client()
    password = "Example-test-password1!"
    patient = {
        "username": "Patient.1",
        "full_name": "Тестовый Пациент",
        "birth_date": "1990-01-01",
        "password": password,
        "password_repeat": password,
    }

    assert client.get("/auth/account").status_code == 302
    assert client.post("/auth/register", data=patient).status_code == 400
    patient["csrf_token"] = _csrf(client.get("/auth/register"))
    weak = {**patient, "password": "all-lowercase", "password_repeat": "all-lowercase"}
    assert "специальный символ" in client.post("/auth/register", data=weak).get_data(as_text=True)
    assert client.post("/auth/register", data=patient).location == "/auth/login?registered=1"
    duplicate = client.post("/auth/register", data=patient)
    assert "Этот логин уже занят" in duplicate.get_data(as_text=True)

    login = {"username": "patient.1", "csrf_token": _csrf(client.get("/auth/login"))}
    bad_login = client.post("/auth/login", data={**login, "password": "wrong"})
    assert "Неверный логин или пароль" in bad_login.get_data(as_text=True)
    assert client.post("/auth/login", data={**login, "password": password}).location == "/auth/account"
    account = client.get("/auth/account")
    assert account.status_code == 200
    assert patient["full_name"] in account.get_data(as_text=True)

    cookie = client.get_cookie("session")
    assert client.post("/auth/logout").status_code == 400
    assert client.post("/auth/logout", data={"csrf_token": _csrf(account)}).location == "/"
    client.set_cookie("session", cookie.value)
    assert client.get("/auth/account").status_code == 302

    with app.app_context():
        user = db.session.execute(select(User)).scalar_one()
        assert user.role.name == "patient"
        assert user.patient.full_name == patient["full_name"]
        assert user.password_hash != password and bcrypt.check_password_hash(user.password_hash, password)
        assert db.session.execute(select(Session)).scalar_one().revoked_at is not None
        assert db.session.scalars(select(LoginAttempt.succeeded).order_by(LoginAttempt.id)).all() == [False, True]
        actions = {(event.action, event.succeeded) for event in db.session.scalars(select(AuditLog))}
        assert {("patient.registered", True), ("auth.login", False), ("auth.login", True),
                ("access.denied", False), ("auth.logout", True)} <= actions


def test_seed_login_works_and_registration_keeps_existing_username_rules():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "BCRYPT_LOG_ROUNDS": 4, "SESSION_COOKIE_SECURE": False,
    })
    username = "rehab-therapist-01@seed.local"
    password = "Example-test-password1!"
    with app.app_context():
        db.create_all()
        db.session.add(User(username=username, role=Role(name="therapist"),
                            password_hash=bcrypt.generate_password_hash(password).decode()))
        db.session.commit()

    client = app.test_client()
    registration = client.post("/auth/register", data={
        "username": "new-patient@seed.local", "password": password, "password_repeat": password,
        "birth_date": "1990-01-01", "full_name": "Тестовый Пациент",
        "csrf_token": _csrf(client.get("/auth/register")),
    })
    assert "Используйте 3–100 латинских букв" in registration.get_data(as_text=True)
    assert client.post("/auth/login", data={
        "username": username, "password": password, "csrf_token": _csrf(client.get("/auth/login")),
    }).location == "/auth/account"
    assert client.get("/auth/account").status_code == 200
