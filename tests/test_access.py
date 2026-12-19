from datetime import date, datetime, timedelta, timezone
import re

from cryptography.fernet import Fernet
from sqlalchemy import select, update

from app import bcrypt, create_app, db
from app.models import AuditLog, LoginAttempt, RehabPlan, Role, User
from app.services.auth import IP_LIMIT, USERNAME_LIMIT, register_patient


PASSWORD = "Example-password1!"


def _app():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": True,
    })
    with app.app_context():
        db.create_all()
        for username in ("first", "second"):
            assert register_patient(username, PASSWORD, username, date(1990, 1, 1))
    return app


def _login(client, username, password=PASSWORD):
    form = client.get("/auth/login", base_url="https://localhost")
    csrf = re.search(r'name="csrf_token"[^>]+value="([^"]+)"', form.get_data(as_text=True))[1]
    return client.post("/auth/login", data={
        "username": username, "password": password, "csrf_token": csrf,
    }, base_url="https://localhost", headers={"Referer": "https://localhost/auth/login"})


def test_login_is_rate_limited_by_username_and_ip_and_recovers():
    app = _app()
    client = app.test_client()
    for _ in range(USERNAME_LIMIT):
        assert _login(client, "first", "wrong").status_code == 200
    assert _login(client, "first").status_code == 429
    for index in range(IP_LIMIT - USERNAME_LIMIT):
        assert _login(client, f"unknown-{index}", "wrong").status_code == 200
    assert _login(client, "second").status_code == 429

    with app.app_context():
        blocked = db.session.scalars(select(AuditLog).where(AuditLog.action == "auth.login_blocked")).all()
        assert len(blocked) == 2 and all(not event.succeeded for event in blocked)
        db.session.execute(update(LoginAttempt).values(
            attempted_at=datetime.now(timezone.utc) - timedelta(minutes=16),
        ))
        db.session.commit()

    response = _login(client, "first")
    assert response.location == "/auth/account"
    cookie = response.headers["Set-Cookie"]
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=Lax"))


def test_plan_visibility_and_staff_role_matrix_are_enforced():
    app = _app()
    with app.app_context():
        roles = {name: Role(name=name) for name in ("therapist", "admin")}
        staff = {
            name: User(username=name, role=roles[role], password_hash=bcrypt.generate_password_hash(PASSWORD).decode())
            for name, role in (("therapist", "therapist"), ("other-therapist", "therapist"), ("admin", "admin"))
        }
        patient = db.session.scalar(select(User).where(User.username == "first")).patient
        plan = RehabPlan(status="active", patient=patient, rehabilitologist=staff["therapist"],
                         start_date=date(2026, 1, 1), goal="Синтетическая цель")
        db.session.add_all([plan, *staff.values()])
        db.session.flush()
        plan_id = plan.id
        db.session.commit()

    url = f"/plans/{plan_id}"
    assert app.test_client().get(url, base_url="https://localhost").status_code == 302
    for username, detail_status, workspace_status in (
        ("first", 200, 403), ("second", 404, 403), ("therapist", 200, 200),
        ("other-therapist", 404, 200), ("admin", 404, 200),
    ):
        client = app.test_client()
        assert _login(client, username).status_code == 302
        response = client.get(url, base_url="https://localhost")
        assert response.status_code == detail_status
        assert ("Синтетическая цель" in response.get_data(as_text=True)) == (detail_status == 200)
        assert client.get("/plans/workspace", base_url="https://localhost").status_code == workspace_status
        if username in ("first", "second"):
            plan_list = client.get("/plans/", base_url="https://localhost")
            assert (url in plan_list.get_data(as_text=True)) == (username == "first")

    with app.app_context():
        denied = db.session.scalars(select(AuditLog).where(
            AuditLog.action == "access.denied", AuditLog.target_type == "rehab_plan",
        )).all()
        assert len(denied) == 3 and all(event.target_id == plan_id and not event.succeeded for event in denied)
