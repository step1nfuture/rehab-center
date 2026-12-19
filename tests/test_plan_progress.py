import re
from datetime import date

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import Text, cast, select

from app import bcrypt, create_app, db
from app.models import AuditLog, Patient, PlanItem, ProgressRecord, RehabPlan, RehabRequest, Role, User


PASSWORD = "Example-password1!"
COMMENT = "Синтетический закрытый комментарий"


def _csrf(response):
    return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.get_data(as_text=True))[1]


def _login(app, username):
    client = app.test_client()
    token = _csrf(client.get("/auth/login"))
    assert client.post("/auth/login", data={
        "username": username, "password": PASSWORD, "csrf_token": token,
    }).location == "/auth/account"
    return client, _csrf(client.get("/auth/account"))


def test_patient_completion_progress_and_final_plan_are_scoped_and_audited():
    key = Fernet.generate_key()
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": key.decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
        patient_role = Role(name="patient")
        therapist_role = Role(name="therapist")
        password_hash = bcrypt.generate_password_hash(PASSWORD).decode()
        therapist = User(username="therapist", role=therapist_role, password_hash=password_hash)
        other_therapist = User(username="second-therapist", role=therapist_role, password_hash=password_hash)
        plans = []
        for username, staff in (("patient", therapist), ("second-patient", other_therapist)):
            user = User(username=username, role=patient_role, password_hash=password_hash)
            patient = Patient(user=user, full_name=username, birth_date=date(1990, 1, 1))
            application = RehabRequest(patient=patient, therapist=staff, reason="Тест", status="in_progress")
            plan = RehabPlan(rehab_request=application, patient=patient, rehabilitologist=staff,
                             goal="Тестовая цель", start_date=date(2026, 12, 1), end_date=date(2026, 12, 31))
            plans.append(plan)
        item = PlanItem(plan=plans[0], kind="exercise", title="Упражнение",
                        scheduled_date=date(2026, 12, 5), duration_minutes=10)
        missed = PlanItem(plan=plans[0], kind="exercise", title="Пропущено",
                          scheduled_date=date(2026, 12, 4), duration_minutes=10, status="missed")
        foreign_item = PlanItem(plan=plans[1], kind="exercise", title="Назначение другого пациента",
                               scheduled_date=date(2026, 12, 5), duration_minutes=10)
        foreign_progress = ProgressRecord(plan=plans[1], metrics={"Чужой показатель": 99}, comment="Чужой комментарий")
        db.session.add_all([item, missed, foreign_item, foreign_progress])
        db.session.flush()
        plan_id, foreign_plan_id = (plan.id for plan in plans)
        item_id, missed_id, foreign_item_id = item.id, missed.id, foreign_item.id
        patient_id, therapist_id = plans[0].patient.user_id, therapist.id
        db.session.commit()

    patient, patient_csrf = _login(app, "patient")
    therapist, staff_csrf = _login(app, "therapist")
    other, other_csrf = _login(app, "second-therapist")
    plan_url = f"/plans/{plan_id}"
    complete_url = f"{plan_url}/items/{item_id}/complete"
    patient_data = {"csrf_token": patient_csrf}
    assert patient.post(complete_url, data=patient_data).status_code == 404
    assert therapist.get(f"{plan_url}/progress/new").status_code == 409
    assert therapist.post(f"{plan_url}/complete", data={"csrf_token": staff_csrf}).status_code == 409
    publish = f"{plan_url}/publish"
    assert patient.post(publish, data=patient_data).status_code == 403
    assert other.post(publish, data={"csrf_token": other_csrf}).status_code == 404
    assert therapist.post(publish).status_code == 400
    assert therapist.post(publish, data={"csrf_token": staff_csrf}).status_code == 303
    assert therapist.post(publish, data={"csrf_token": staff_csrf}).status_code == 409
    assert patient.post(f"/plans/{foreign_plan_id}/items/{foreign_item_id}/complete", data=patient_data).status_code == 404
    assert patient.post(f"{plan_url}/items/{foreign_item_id}/complete", data=patient_data).status_code == 404
    assert patient.post(f"{plan_url}/items/{missed_id}/complete", data=patient_data).status_code == 409
    assert patient.post(complete_url).status_code == 400
    assert patient.post(complete_url, data=patient_data).location == plan_url
    assert patient.post(complete_url, data=patient_data).status_code == 409
    assert "Выполнено" in patient.get(plan_url).get_data(as_text=True)
    assert patient.get(f"/plans/{foreign_plan_id}").status_code == 404

    progress_url = f"{plan_url}/progress/new"
    progress_data = {"metrics": '{"Повторения": 12, "Длительность": 4.5}',
                     "comment": COMMENT, "csrf_token": staff_csrf}
    assert other.post(progress_url, data={**progress_data, "csrf_token": other_csrf}).status_code == 404
    for invalid in ('{"Повторения": true}', '{"Повторения": NaN}', '["Повторения"]'):
        invalid_response = therapist.post(progress_url, data={**progress_data, "metrics": invalid})
        assert "именованных числовых показателей" in invalid_response.get_data(as_text=True)
    assert therapist.post(progress_url, data=progress_data).location == plan_url
    assert COMMENT in therapist.get(plan_url).get_data(as_text=True)
    patient_page = patient.get(plan_url).get_data(as_text=True)
    assert "Повторения — 12" in patient_page and "Длительность — 4.5" in patient_page
    assert COMMENT not in patient_page and "Чужой показатель" not in patient_page

    with app.app_context():
        assert db.session.get(RehabPlan, plan_id).status == "active"
        assert db.session.get(PlanItem, missed_id).status == "missed"
        assert db.session.get(PlanItem, foreign_item_id).status == "scheduled"
        raw = db.session.scalar(select(cast(ProgressRecord.comment, Text)).where(ProgressRecord.plan_id == plan_id))
        assert raw != COMMENT and Fernet(key).decrypt(raw).decode() == COMMENT

    finish_url = f"{plan_url}/complete"
    assert therapist.post(finish_url, data={"csrf_token": staff_csrf}).location == plan_url
    assert therapist.post(finish_url, data={"csrf_token": staff_csrf}).status_code == 409
    for url in (f"{plan_url}/edit", f"{plan_url}/items/new",
                f"{plan_url}/items/{item_id}/edit", f"{plan_url}/items/{item_id}/delete", progress_url):
        assert therapist.post(url, data={"csrf_token": staff_csrf}).status_code == 409
    assert patient.post(complete_url, data=patient_data).status_code == 409
    page = therapist.get(plan_url).get_data(as_text=True)
    assert "Завершён" in page and "Изменить план" not in page and "Добавить показатели" not in page
    assert "Повторения — 12" in patient.get(plan_url).get_data(as_text=True)
    with app.app_context():
        plan = db.session.get(RehabPlan, plan_id)
        assert plan.status == "completed" and plan.rehab_request.status == "completed"
        progress = db.session.execute(select(ProgressRecord).where(ProgressRecord.plan_id == plan_id)).scalar_one()
        for action, actor_id, target_id in (
            ("plan_item.completed", patient_id, item_id),
            ("rehab_plan.activated", therapist_id, plan_id),
            ("progress_record.created", therapist_id, progress.id),
            ("rehab_plan.completed", therapist_id, plan_id),
            ("rehab_request.completed", therapist_id, plan.request_id),
        ):
            event = db.session.execute(select(AuditLog).where(AuditLog.action == action)).scalar_one()
            assert event.actor_id == actor_id and event.target_id == target_id and event.succeeded
