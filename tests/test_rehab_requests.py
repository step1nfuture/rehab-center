from datetime import date
import re

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import select, text

from app import bcrypt, create_app, db
from app.models import RehabRequest, Role, User
from app.services.auth import register_patient


def _csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def _login(client, username):
    login = client.get("/auth/login")
    response = client.post("/auth/login", data={
        "username": username, "password": "example-password", "csrf_token": _csrf(login),
    })
    assert response.location == "/auth/account"


def test_patients_can_submit_and_view_only_their_own_requests():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-key",
        "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
        for username in ("first", "second"):
            assert register_patient(username, "example-password", username, date(1990, 1, 1))
        db.session.add(User(
            username="staff",
            password_hash=bcrypt.generate_password_hash("example-password").decode(),
            role=Role(name="rehabilitologist"),
        ))
        db.session.commit()

    url = "/patients/requests"
    first = app.test_client()
    assert first.get(url).status_code == 302
    _login(first, "first")
    assert 'href="/patients/requests"' in first.get("/auth/account").get_data(as_text=True)
    reason = "Причина обращения первого пациента <script></script>"
    assert first.post(url, data={"reason": reason}).status_code == 400
    token = _csrf(first.get(url))
    for invalid in ("   ", "a" * 2001):
        assert first.post(url, data={"reason": invalid, "csrf_token": token}).status_code == 200
    response = first.post(url, data={"reason": reason, "csrf_token": token, "status": "completed"})
    assert response.location == url
    page = first.get(url).get_data(as_text=True)
    assert "Причина обращения первого пациента &lt;script&gt;&lt;/script&gt;" in page
    assert reason not in page and "Подана" in page

    second = app.test_client()
    _login(second, "second")
    assert "Причина обращения первого пациента" not in second.get(url).get_data(as_text=True)
    with app.app_context():
        request_id = db.session.execute(select(RehabRequest.id)).scalar_one()
    assert second.get(f"/plans/requests/{request_id}").status_code == 403

    staff = app.test_client()
    _login(staff, "staff")
    assert staff.get(url).status_code == 403

    with app.app_context():
        request = db.session.execute(select(RehabRequest)).scalar_one()
        assert request.patient.user.username == "first"
        assert request.reason == reason and request.status == "submitted"
        assert db.session.scalar(text("SELECT reason FROM rehab_requests")) != reason
