import re
from datetime import date, datetime, timezone

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import AuditLog, Patient, Role, Session, User


PASSWORD = "Example-password1!"


def _app():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "BCRYPT_LOG_ROUNDS": 4, "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
    return app


def _create_staff(app, username, role):
    result = app.test_cli_runner().invoke(args=[f"create-{role}", username], input=f"{PASSWORD}\n{PASSWORD}\n")
    assert result.exit_code == 0, result.output
    assert PASSWORD not in result.output


def _csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def _login(app, username):
    client = app.test_client()
    token = _csrf(client.get("/auth/login"))
    assert client.post("/auth/login", data={
        "username": username, "password": PASSWORD, "csrf_token": token,
    }).location == "/auth/account"
    return client, _csrf(client.get("/auth/account"))


def test_accounts_search_and_pagination():
    app = _app()
    _create_staff(app, "admin", "admin")
    with app.app_context():
        role = Role(name="therapist")
        for i in range(35):
            db.session.add(User(username=f"doctor-{i:02}", role=role, password_hash="unused"))
        db.session.commit()
    admin, _ = _login(app, "admin")
    first = admin.get("/admin/users?q=doctor-")
    assert first.status_code == 200 and "doctor-00" in first.text and "doctor-34" not in first.text
    second = admin.get("/admin/users?q=doctor-&page=2")
    assert second.status_code == 200 and "doctor-34" in second.text and "doctor-00" not in second.text
    assert "doctor-12" in admin.get("/admin/users?q=doctor-12").text


def test_admin_panel_guards_accounts_and_revokes_sessions():
    app = _app()
    weak = app.test_cli_runner().invoke(args=["create-admin", "bad-admin"], input="weak-password\nweak-password\n")
    assert weak.exit_code != 0 and "одну букву и одну цифру" in weak.output and "weak-password" not in weak.output
    _create_staff(app, "admin-one", "admin")
    _create_staff(app, "staff-one", "therapist")
    with app.app_context():
        admin_user = db.session.scalar(select(User).where(User.username == "admin-one"))
        staff_user = db.session.scalar(select(User).where(User.username == "staff-one"))
        assert bcrypt.check_password_hash(admin_user.password_hash, PASSWORD)
        admin_id, staff_id = admin_user.id, staff_user.id
        patient_user = User(username="patient-one", password_hash=admin_user.password_hash, role=Role(name="patient"))
        db.session.add(Patient(user=patient_user, full_name="Клинический профиль",
                               diagnosis="Синтетический диагноз", birth_date=date(1990, 1, 1)))
        db.session.flush()
        patient_id = patient_user.id
        db.session.commit()

    anon = app.test_client()
    assert anon.get("/admin/").status_code == 302
    staff, staff_csrf = _login(app, "staff-one")
    for url in ("/admin/", "/admin/users", "/admin/audit"):
        assert staff.get(url).status_code == 403
    assert staff.post(f"/admin/users/{admin_id}/block", data={"csrf_token": staff_csrf}).status_code == 403

    admin, token = _login(app, "admin-one")
    data = {"csrf_token": token}
    assert admin.get("/admin/").status_code == 200
    accounts = admin.get("/admin/users").get_data(as_text=True)
    assert "staff-one" in accounts and "Клинический профиль" not in accounts
    name_url = f"/admin/users/{staff_id}/name"
    assert staff.post(name_url, data={"csrf_token": staff_csrf}).status_code == 403
    assert admin.post(name_url).status_code == 400
    assert admin.post(name_url, data={**data, "therapist_name": "123"}, follow_redirects=True).text.find("Укажите фамилию") >= 0
    assert admin.post(name_url, data={**data, "therapist_name": "Волкова Анна Ивановна"}).status_code == 303
    assert "Волкова Анна Ивановна" in admin.get("/admin/users").text
    assert admin.post(f"/admin/users/{admin_id}/block", data=data).status_code == 409
    assert admin.post(f"/admin/users/{admin_id}/role", data={**data, "role": "therapist"}).status_code == 409
    assert admin.post(f"/admin/users/{staff_id}/role", data={**data, "role": "patient"}).status_code == 409
    assert admin.post(f"/admin/users/{staff_id}/role", data={**data, "role": "guest"}).status_code == 400
    assert admin.post(f"/admin/users/{staff_id}/block").status_code == 400
    assert admin.post(f"/admin/users/{staff_id}/block", data=data).status_code == 303
    assert staff.get("/auth/account").status_code == 302
    assert admin.post(f"/admin/users/{staff_id}/unblock", data=data).status_code == 303
    assert staff.get("/auth/account").status_code == 302
    staff, _ = _login(app, "staff-one")
    assert admin.post(f"/admin/users/{staff_id}/role", data={**data, "role": "admin"}).status_code == 303
    assert staff.get("/admin/").status_code == 302
    promoted, promoted_csrf = _login(app, "staff-one")
    assert promoted.get("/admin/").status_code == 200
    assert admin.post(f"/admin/users/{admin_id}/role", data={**data, "role": "therapist"}).location == "/auth/login"
    assert admin.get("/admin/").status_code == 302
    assert promoted.post(f"/admin/users/{patient_id}/role", data={
        "csrf_token": promoted_csrf, "role": "admin",
    }).status_code == 303
    promoted_patient, _ = _login(app, "patient-one")
    assert "Клинический профиль" not in promoted_patient.get("/auth/account").get_data(as_text=True)
    assert promoted_patient.get("/patients/requests").status_code == 403

    with app.app_context():
        audit = db.session.scalars(select(AuditLog).where(AuditLog.target_id == staff_id)).all()
        assert {"user.blocked", "user.unblocked", "user.role_changed"} <= {event.action for event in audit}
        assert db.session.scalar(select(Session).where(Session.user_id == staff_id, Session.revoked_at.is_not(None)))


def test_audit_filters_by_event_and_moscow_date_and_preserves_filters_on_next_page():
    app = _app()
    _create_staff(app, "admin-one", "admin")
    with app.app_context():
        admin = db.session.scalar(select(User).where(User.username == "admin-one"))
        events = [
            AuditLog(actor=admin, action="test.match", target_type="record", target_id=index,
                     occurred_at=datetime(2026, 12, 7, 21, tzinfo=timezone.utc), succeeded=True)
            for index in range(1, 22)
        ]
        events.extend([
            AuditLog(action="test.match", target_type="earlier-record",
                     occurred_at=datetime(2026, 12, 7, 20, 59, tzinfo=timezone.utc), succeeded=True),
            AuditLog(action="test.other", target_type="different-event",
                     occurred_at=datetime(2026, 12, 7, 21, 1, tzinfo=timezone.utc), succeeded=True),
        ])
        db.session.add_all(events)
        db.session.commit()

    admin, _ = _login(app, "admin-one")
    assert "different-event" in admin.get("/admin/audit").get_data(as_text=True)
    filters = {"action": "test.match", "date_from": "2026-12-08", "date_to": "2026-12-08"}
    page = admin.get("/admin/audit", query_string=filters).get_data(as_text=True)
    assert "Страница 1 из 2" in page and "record #21" in page
    assert "earlier-record" not in page and "different-event" not in page
    assert "action=test.match" in page and "date_from=2026-12-08" in page
    second = admin.get("/admin/audit", query_string={**filters, "page": 2}).get_data(as_text=True)
    assert "Страница 2 из 2" in second and "record #1" in second and "record #21" not in second
    invalid = admin.get("/admin/audit", query_string={**filters, "date_to": "2026-12-07"}).get_data(as_text=True)
    assert "Дата окончания должна быть не раньше" in invalid and "record #21" not in invalid


def test_audit_filter_treats_quotes_as_data():
    app = _app()
    _create_staff(app, "admin-one", "admin")
    action = "test.patient's event"
    with app.app_context():
        db.session.add_all([
            AuditLog(action=action, target_type="quoted-event", succeeded=True),
            AuditLog(action="test.other", target_type="unrelated-event", succeeded=True),
        ])
        db.session.commit()

    admin, _ = _login(app, "admin-one")
    response = admin.get("/admin/audit", query_string={"action": action})
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "quoted-event" in page and "unrelated-event" not in page

    response = admin.get("/admin/audit", query_string={"action": "test.unknown'"})
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "quoted-event" not in page and "unrelated-event" not in page
