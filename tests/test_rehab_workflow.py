import re
from datetime import datetime, timedelta

from cryptography.fernet import Fernet
from flask_migrate import upgrade
from sqlalchemy import select

from app import create_app, db
from app.models import AuditLog, PlanItem, ProgressRecord, RehabPlan, RehabRequest, User
from app.services.equipment import BOOKING_TIMEZONE


PASSWORD = "Example-password1!"


def _body(response):
    return response.get_data(as_text=True)


def _submit(client, path, form_page, **fields):
    form = client.get(form_page)
    assert form.status_code == 200
    token = re.search(r'name="csrf_token"[^>]+value="([^"]+)"', _body(form))[1]
    return client.post(path, data={"csrf_token": token, **fields})


def _sign_in(client, username):
    assert _submit(client, "/auth/login", "/auth/login", username=username,
                   password=PASSWORD).location == "/auth/account"


def test_rehabilitation_workflow_from_patient_request_to_completed_plan():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-key", "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
    runner = app.test_cli_runner()
    for role, username in (("admin", "workflow-admin"), ("therapist", "workflow-therapist")):
        result = runner.invoke(args=[f"create-{role}", username], input=f"{PASSWORD}\n{PASSWORD}\n")
        assert result.exit_code == 0, result.output

    patient, admin, therapist = (app.test_client() for _ in range(3))
    registration = _submit(
        patient, "/auth/register", "/auth/register", username="workflow-patient",
        full_name="Демонстрационный Пациент", birth_date="1990-01-01",
        password=PASSWORD, password_repeat=PASSWORD,
    )
    assert registration.location == "/auth/login?registered=1"
    _sign_in(patient, "workflow-patient")
    _sign_in(admin, "workflow-admin")
    _sign_in(therapist, "workflow-therapist")

    patient_requests = "/patients/requests"
    assert patient_requests in _body(patient.get("/auth/account"))
    reason = "Демонстрационная причина обращения"
    assert _submit(patient, patient_requests, patient_requests, reason=reason).location == patient_requests
    assert "Подана" in _body(patient.get(patient_requests))
    with app.app_context():
        application_id = db.session.execute(select(RehabRequest.id)).scalar_one()
        users = {user.username: user.id for user in db.session.scalars(select(User))}
    therapist_id = users["workflow-therapist"]

    queue = "/admin/requests"
    assignment_url = f"{queue}/{application_id}/assign"
    queue_page = _body(admin.get(queue))
    assert assignment_url in queue_page and reason not in queue_page
    assert _submit(admin, assignment_url, queue, therapist_id=therapist_id).location == queue
    assert "Назначен реабилитолог" in _body(patient.get(patient_requests))

    request_url = f"/plans/requests/{application_id}"
    create_url = f"{request_url}/create-plan"
    workspace = _body(therapist.get("/plans/workspace"))
    assert request_url in workspace and create_url in workspace
    assert reason in _body(therapist.get(request_url))
    goal = "Восстановить подвижность"
    today = datetime.now(BOOKING_TIMEZONE).date()
    created = _submit(therapist, create_url, create_url, goal=goal,
                      start_date=today.isoformat(), end_date=(today + timedelta(days=10)).isoformat())
    assert created.status_code == 303
    plan_url = created.location
    assert "В работе" in _body(patient.get(patient_requests))
    assert "state-in_progress" in _body(patient.get(patient_requests))
    assert "state-draft" in _body(therapist.get(plan_url))
    assert plan_url not in _body(patient.get("/plans/"))

    item_url = f"{plan_url}/items/new"
    title = "Упражнение на подвижность"
    assert _submit(therapist, item_url, item_url, title=title, kind="exercise",
                   scheduled_date=today.isoformat(), duration_minutes="15", equipment_id="0").location == plan_url
    with app.app_context():
        item_id = db.session.execute(select(PlanItem.id)).scalar_one()
    assert _submit(therapist, f"{plan_url}/publish", plan_url).location == plan_url
    assert plan_url in _body(patient.get("/plans/"))
    complete_item_url = f"{plan_url}/items/{item_id}/complete"
    assert complete_item_url in _body(patient.get(plan_url))
    assert "state-active" in _body(patient.get("/plans/"))
    assert "state-scheduled" in _body(patient.get(plan_url))
    assert _submit(patient, complete_item_url, plan_url).location == plan_url
    therapist_plan = _body(therapist.get(plan_url))
    assert title in therapist_plan and "Выполнено" in therapist_plan

    progress_url = f"{plan_url}/progress/new"
    comment = "Демонстрационный закрытый комментарий"
    assert _submit(therapist, progress_url, progress_url, metrics='{"Повторения": 12}',
                   comment=comment).location == plan_url
    assert _submit(therapist, f"{plan_url}/complete", plan_url).location == plan_url
    final_page = patient.get(plan_url)
    assert final_page.status_code == 200
    html = _body(final_page)
    assert "state-completed" in html
    assert all(value in html for value in (goal, title, "Выполнено", "Повторения — 12", "Завершён"))
    assert comment not in html and complete_item_url not in html
    assert "Завершена" in _body(patient.get(patient_requests))

    with app.app_context():
        application = db.session.get(RehabRequest, application_id)
        plan = db.session.execute(select(RehabPlan)).scalar_one()
        progress = db.session.execute(select(ProgressRecord)).scalar_one()
        assert application.status == plan.status == "completed" and plan.request_id == application.id
        assert plan.rehabilitologist_id == therapist_id and plan.patient.user_id == users["workflow-patient"]
        assert progress.plan_id == plan.id and progress.metrics == {"Повторения": 12}
        assert db.session.get(PlanItem, item_id).status == "completed"
        audit = {(event.action, event.actor_id, event.target_id) for event in db.session.scalars(
            select(AuditLog).where(AuditLog.succeeded.is_(True)),
        )}
        assert {
            ("rehab_request.created", users["workflow-patient"], application_id),
            ("rehab_request.assigned", users["workflow-admin"], application_id),
            ("rehab_plan.created", therapist_id, plan.id),
            ("plan_item.completed", users["workflow-patient"], item_id),
            ("progress_record.created", therapist_id, progress.id),
            ("rehab_plan.completed", therapist_id, plan.id),
        } <= audit
