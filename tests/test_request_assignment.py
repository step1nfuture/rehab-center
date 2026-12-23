import re
from datetime import date, datetime, timedelta

from cryptography.fernet import Fernet
from flask_migrate import downgrade, upgrade
from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import AuditLog, Equipment, PlanItem, RehabPlan, RehabRequest, Role, User
from app.services.auth import register_patient
from app.services.equipment import BOOKING_TIMEZONE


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


def test_assignment_and_plan_lifecycle_enforce_access_and_audit():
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
        equipment = Equipment(name="Велотренажёр", equipment_type="bike", inventory_number="TEST-001")
        db.session.add_all([other, inactive, equipment])
        db.session.flush()
        therapist_id, other_id, inactive_id, admin_id = therapist.id, other.id, inactive.id, admin.id
        equipment_id = equipment.id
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
    therapist_client, other_client = _login(app, "therapist"), _login(app, "other")
    detail_url = f"{staff_url}/{request_id}"
    workspace = therapist_client.get("/plans/workspace").get_data(as_text=True)
    assert detail_url in workspace and REASON not in workspace
    assert detail_url not in other_client.get("/plans/workspace").get_data(as_text=True)
    assert detail_url in therapist_client.get(staff_url).get_data(as_text=True)
    assert REASON in therapist_client.get(detail_url).get_data(as_text=True)
    assert other_client.get(detail_url).status_code == 404
    assert admin.get(detail_url).status_code == 403
    assert admin.get(staff_url).status_code == 403

    with app.app_context():
        request = db.session.get(RehabRequest, request_id)
        assert request.status == "assigned" and request.assigned_therapist_id == therapist_id
        audit = db.session.execute(select(AuditLog).where(
            AuditLog.action == "rehab_request.assigned",
        )).scalar_one()
        assert audit.actor_id == admin_id and audit.target_id == request_id and audit.succeeded
        viewed = db.session.execute(select(AuditLog).where(
            AuditLog.action == "rehab_request.viewed", AuditLog.target_id == request_id,
        )).scalar_one()
        assert viewed.actor_id == therapist_id and viewed.succeeded

    create_url = f"{staff_url}/{request_id}/create-plan"
    assert other_client.get(create_url).status_code == 404
    assert admin.get(create_url).status_code == 403
    assert patient.get(create_url).status_code == 403
    assert therapist_client.post(create_url, data={"goal": "Цель"}).status_code == 400
    form = therapist_client.get(create_url)
    assert form.status_code == 200 and REASON not in form.get_data(as_text=True)
    today = datetime.now(BOOKING_TIMEZONE).date()
    start = today + timedelta(days=1)
    yesterday = (today - timedelta(days=1)).isoformat()
    end = (start + timedelta(days=18)).isoformat()
    payload = {
        "start_date": start.isoformat(), "end_date": today.isoformat(),
        "goal": "Восстановить подвижность", "csrf_token": _csrf(form),
    }
    invalid = therapist_client.post(create_url, data=payload)
    assert "Дата окончания должна быть не раньше" in invalid.get_data(as_text=True)
    payload["end_date"] = end
    past = therapist_client.post(create_url, data={**payload, "start_date": yesterday})
    assert past.status_code == 200 and "Дата начала не может быть раньше" in past.text
    created = therapist_client.post(create_url, data=payload)
    assert created.status_code == 303
    assert therapist_client.post(create_url, data=payload).location == created.location
    assert created.location in therapist_client.get(staff_url).get_data(as_text=True)
    assert patient.get(created.location).status_code == 404
    assert created.location not in patient.get("/plans/").text
    assert payload["goal"] in therapist_client.get(created.location).text
    assert therapist_client.post(created.location + "/publish", data=payload).status_code == 409
    assert other_client.get(created.location).status_code == 404
    assert "В работе" in patient.get(patient_url).get_data(as_text=True)

    with app.app_context():
        plan = db.session.execute(select(RehabPlan)).scalar_one()
        assert plan.request_id == request_id and plan.rehabilitologist_id == therapist_id
        assert plan.patient_id == db.session.get(RehabRequest, request_id).patient_id
        assert plan.status == "draft"
        audit = db.session.execute(select(AuditLog).where(AuditLog.action == "rehab_plan.created")).scalar_one()
        assert audit.target_id == plan.id and audit.actor_id == therapist_id
        assert db.session.scalar(select(AuditLog).where(
            AuditLog.action == "rehab_plan.viewed", AuditLog.target_id == plan.id,
        ))
        plan_id = plan.id

    edit_url = f"{created.location}/edit"
    item_url = f"{created.location}/items/new"
    assert other_client.get(edit_url).status_code == 404
    assert other_client.get(item_url).status_code == 404
    assert other_client.post(edit_url, data={
        **payload, "csrf_token": _csrf(other_client.get("/auth/account")),
    }).status_code == 404

    token = _csrf(therapist_client.get(item_url))
    item_data = {
        "title": "Упражнение", "kind": "exercise", "scheduled_date": (start + timedelta(days=8)).isoformat(),
        "duration_minutes": "15", "equipment_id": equipment_id, "csrf_token": token,
    }
    for fields, error in (
        ({"scheduled_date": (start + timedelta(days=20)).isoformat()}, "Дата назначения должна входить"),
        ({"duration_minutes": "0"}, "Длительность должна быть от 1 до 1440"),
        ({"duration_minutes": "9" * 5000}, "Длительность должна быть от 1 до 1440"),
        ({"duration_minutes": "1.5"}, "Введите целое число минут"),
        ({"equipment_id": 999999}, None),
    ):
        response = therapist_client.post(item_url, data={**item_data, **fields})
        assert response.status_code == 200
        if error:
            assert error in response.get_data(as_text=True)
    assert therapist_client.post(item_url, data=item_data).location == created.location
    assert therapist_client.post(created.location + "/publish", data=payload).status_code == 303
    patient_page = patient.get(created.location).get_data(as_text=True)
    assert "Упражнение" in patient_page and "Велотренажёр" in patient_page
    assert "Удалить назначение" not in patient_page

    with app.app_context():
        item = db.session.execute(select(PlanItem)).scalar_one()
        item_id = item.id
        assert item.plan_id == plan_id and item.equipment_id == equipment_id

    item_edit_url = f"{created.location}/items/{item_id}/edit"
    item_delete_url = f"{created.location}/items/{item_id}/delete"
    assert other_client.get(item_edit_url).status_code == 404
    assert therapist_client.post(item_edit_url, data={
        **item_data, "title": "Процедура", "kind": "procedure", "equipment_id": "0", "duration_minutes": "1440",
    }).location == created.location
    plan_edit = {**payload, "goal": "Обновлённая цель", "csrf_token": token}
    shortened = therapist_client.post(edit_url, data={**plan_edit, "end_date": (start + timedelta(days=7)).isoformat()})
    assert "Срок плана должен включать даты всех назначений" in shortened.get_data(as_text=True)
    assert therapist_client.post(edit_url, data=plan_edit).location == created.location
    with app.app_context():
        assert db.session.get(PlanItem, item_id).duration_minutes == 1440
    assert therapist_client.post(item_delete_url).status_code == 400
    assert therapist_client.post(item_delete_url, data={"csrf_token": token}).location == created.location

    with app.app_context():
        assert db.session.get(PlanItem, item_id) is None
        for action, target_id in (
            ("rehab_request.started", request_id), ("rehab_plan.updated", plan_id),
            ("plan_item.created", item_id), ("plan_item.updated", item_id), ("plan_item.deleted", item_id),
        ):
            event = db.session.execute(select(AuditLog).where(AuditLog.action == action)).scalar_one()
            assert event.actor_id == therapist_id and event.target_id == target_id and event.succeeded
        request = db.session.get(RehabRequest, request_id)
        request.assigned_therapist_id = other_id
        db.session.commit()

    assert therapist_client.get(edit_url).status_code == 404
    assert other_client.get(edit_url).status_code == 404
    with app.app_context():
        db.session.get(RehabRequest, request_id).assigned_therapist_id = therapist_id
        db.session.commit()
        db.session.remove()
        downgrade(revision="48e092ad6c67")
        upgrade()
        restored = db.session.get(RehabRequest, request_id)
        assert restored.status == "in_progress" and restored.assigned_therapist_id == therapist_id
        assert restored.plan is not None
