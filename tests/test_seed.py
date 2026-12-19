import json
import os
from collections import Counter
from datetime import date, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from flask_migrate import downgrade, upgrade

import config
from app import bcrypt, create_app, db
from app.models import (
    AuditLog, Equipment, EquipmentBooking, Patient, PlanItem, ProgressRecord,
    RehabPlan, RehabRequest, Role, User,
)
from app.services.equipment import BOOKING_TIMEZONE
from scripts import seed

AS_OF = date(2026, 12, 10)
SEED_ARGS = ["--plans", "50", "--allow-small", "--seed", "42", "--as-of", AS_OF.isoformat()]


@pytest.fixture
def seed_app(monkeypatch):
    database_url = os.getenv("SEED_TEST_DATABASE_URL")
    key = Fernet.generate_key()
    options = {
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": database_url or "sqlite:///:memory:",
        "FERNET_KEY": key.decode(),
    }
    engine = None
    schema = f"seed_test_{uuid4().hex}"
    if database_url:
        engine = sa.create_engine(database_url)
        with engine.begin() as connection:
            connection.execute(sa.schema.CreateSchema(schema))
        options["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "connect_args": {"options": f"-csearch_path={schema}"},
        }

    try:
        app = create_app(options)
        monkeypatch.setattr(seed, "create_app", lambda: app)
        monkeypatch.setattr(seed, "production_enabled", lambda: False)
        with app.app_context():
            if database_url:
                assert db.session.scalar(sa.select(sa.func.current_schema())) == schema
                assert db.session.scalar(sa.select(sa.func.to_regclass("alembic_version"))) is None
                db.session.rollback()
            upgrade()
            if not database_url:
                db.session.execute(sa.text("PRAGMA foreign_keys = ON"))
                db.session.commit()
            yield Fernet(key)
    finally:
        if engine is not None:
            with engine.begin() as connection:
                connection.execute(sa.schema.DropSchema(schema, cascade=True))
            engine.dispose()


def local_date(value):
    return value.astimezone(BOOKING_TIMEZONE).date() if value.tzinfo else value.date()


def test_seed_connects_records_and_books_available_equipment(seed_app):
    seed.main(SEED_ARGS)
    plans = db.session.scalars(sa.select(RehabPlan)).all()
    assert Counter(plan.status for plan in plans) == {"completed": 30, "active": 15, "draft": 5}
    request_ids = db.session.scalars(sa.select(RehabRequest.id)).all()
    assert sorted(plan.request_id for plan in plans) == sorted(request_ids)
    load = Counter(plan.rehabilitologist_id for plan in plans)
    assert len(load) >= 8 and len(set(load.values())) > 1

    appointment_slots = set()
    for plan in plans:
        request = plan.rehab_request
        assert plan.patient_id == request.patient_id
        assert plan.rehabilitologist_id == request.assigned_therapist_id
        assert plan.patient.user.username.endswith("@seed.local")
        assert plan.rehabilitologist.role.name == "therapist"
        assert AS_OF - timedelta(days=365) <= local_date(request.created_at) <= plan.start_date
        assert 14 <= (plan.end_date - plan.start_date).days <= 84
        assert plan.items
        for item in plan.items:
            assert plan.start_date <= item.scheduled_date <= plan.end_date
            appointment_slots.add((plan.patient_id, item.equipment_id, item.scheduled_date))
        if plan.status == "completed":
            assert request.status == "completed" and plan.end_date < AS_OF
            assert all(item.status in {"completed", "missed"} for item in plan.items)
            assert plan.progress_records
            for record in plan.progress_records:
                assert plan.start_date <= local_date(record.recorded_at) <= plan.end_date
                assert record.comment and record.metrics
                assert all(isinstance(value, (int, float)) for value in record.metrics.values())
        else:
            assert request.status == "in_progress"
            if plan.status == "active":
                assert plan.start_date < AS_OF < plan.end_date
                assert any(item.status == "scheduled" for item in plan.items)

    equipment = db.session.scalars(sa.select(Equipment)).all()
    assert len(equipment) == 20
    assert len({machine.equipment_type for machine in equipment}) > 1
    assert {machine.condition for machine in equipment} == {"available", "maintenance", "out_of_service"}
    bookings = db.session.scalars(sa.select(EquipmentBooking).order_by(EquipmentBooking.starts_at)).all()
    assert bookings
    latest_ends = {}
    for booking in bookings:
        assert booking.equipment.condition == "available"
        assert (booking.patient_id, booking.equipment_id, local_date(booking.starts_at)) in appointment_slots
        assert local_date(booking.starts_at) == local_date(booking.ends_at)
        if booking.equipment_id in latest_ends:
            assert latest_ends[booking.equipment_id] <= booking.starts_at
        latest_ends[booking.equipment_id] = booking.ends_at
    assert db.session.scalar(sa.select(sa.func.count()).select_from(AuditLog)) == 0


def test_seed_encrypts_fields_in_storage(seed_app):
    seed.main(SEED_ARGS)
    models_and_columns = (
        (Patient, ("phone", "passport", "snils", "diagnosis")),
        (RehabRequest, ("reason",)),
        (RehabPlan, ("goal",)),
        (PlanItem, ("title",)),
        (ProgressRecord, ("comment", "metrics")),
    )
    for model, column_names in models_and_columns:
        rows = db.session.scalars(sa.select(model).order_by(model.id)).all()
        # SQL identifiers come exclusively from the fixed cases above.
        columns = ", ".join(column_names)
        stored = db.session.execute(sa.text(f"SELECT {columns} FROM {model.__tablename__} ORDER BY id")).all()
        for model_row, stored_row in zip(rows, stored, strict=True):
            for name, ciphertext in zip(column_names, stored_row, strict=True):
                plaintext = getattr(model_row, name)
                assert plaintext and plaintext != ciphertext
                decoded = seed_app.decrypt(ciphertext.encode()).decode()
                if name == "metrics":
                    decoded = json.loads(decoded)
                assert decoded == plaintext

    hashes = db.session.scalars(sa.select(User.password_hash).distinct()).all()
    assert len(hashes) == 1
    assert bcrypt.check_password_hash(hashes[0], seed.DEMO_PASSWORD)


def test_encryption_migration_preserves_existing_rehabilitation_fields(seed_app):
    previous_revision = "2a5051c8b3f7"
    downgrade(revision=previous_revision)
    patient = Patient(full_name="Synthetic patient", birth_date=date(1990, 1, 1))
    # Эта ревизия предшествует добавлению therapist_name.
    role = Role(name="therapist")
    db.session.add_all([patient, role])
    db.session.flush()
    therapist_id = db.session.scalar(sa.insert(User.__table__).values(
        username="synthetic-therapist", role_id=role.id, password_hash="unused",
    ).returning(User.id))

    goal = "Восстановить подвижность"
    title = "Я" * 255
    metrics = {"угол": 12.5, "сила": 3}
    db.session.execute(sa.text(
        "INSERT INTO rehab_plans (id, patient_id, rehabilitologist_id, start_date, goal) "
        "VALUES (1, :patient, :therapist, :day, :goal)"
    ).bindparams(sa.bindparam("day", type_=sa.Date())), {
        "patient": patient.id, "therapist": therapist_id, "day": AS_OF, "goal": goal,
    })
    db.session.execute(sa.text(
        "INSERT INTO plan_items (id, plan_id, kind, title, scheduled_date, duration_minutes) "
        "VALUES (1, 1, 'exercise', :title, :day, 10)"
    ).bindparams(sa.bindparam("day", type_=sa.Date())), {"title": title, "day": AS_OF})
    db.session.execute(sa.text(
        "INSERT INTO progress_records (id, plan_id, metrics) VALUES (1, 1, :metrics)"
    ).bindparams(sa.bindparam("metrics", type_=sa.JSON())), {"metrics": metrics})
    db.session.commit()
    db.session.remove()

    upgrade()
    assert db.session.get(RehabPlan, 1).goal == goal
    assert db.session.get(PlanItem, 1).title == title
    assert db.session.get(ProgressRecord, 1).metrics == metrics
    assert db.session.scalar(sa.text("SELECT title FROM plan_items WHERE id = 1")) != title
    assert "угол" not in db.session.scalar(sa.text("SELECT metrics FROM progress_records WHERE id = 1"))


def test_seed_is_idempotent_and_reset_preserves_real_records(seed_app, capsys):
    patient_role, therapist_role = Role(name="patient"), Role(name="therapist")
    real_user = User(username="real-patient", password_hash="existing-hash", role=patient_role)
    real_staff = User(username="real-therapist", password_hash="existing-hash", role=therapist_role)
    real_patient = Patient(user=real_user, full_name="Пациент базы", birth_date=date(1980, 1, 1))
    real_request = RehabRequest(patient=real_patient, therapist=real_staff, reason="Существующая заявка")
    real_plan = RehabPlan(patient=real_patient, rehab_request=real_request, rehabilitologist=real_staff,
                          start_date=AS_OF, goal="Цель существующего плана")
    real_log = AuditLog(actor=real_staff, action="existing.event", succeeded=True)
    db.session.add_all((real_plan, real_log))
    db.session.commit()
    real_id = real_plan.id
    db.session.rollback()

    tracked = (User, Patient, RehabRequest, RehabPlan, PlanItem, ProgressRecord, Equipment, EquipmentBooking)

    def ids():
        return {model: db.session.scalars(sa.select(model.id).order_by(model.id)).all() for model in tracked}

    def profiles():
        return db.session.execute(sa.select(User.username, Patient.full_name, Patient.phone, RehabPlan.start_date)
                                  .join(User.patient).join(Patient.plans).order_by(User.username)).all()

    seed.main(SEED_ARGS)
    original_ids = ids()
    original_profiles = profiles()
    db.session.rollback()
    seed.main(SEED_ARGS)
    assert ids() == original_ids
    output = capsys.readouterr().out
    assert "50/50 обработано, 0 добавлено" in output
    assert "rehab_plans: 51" in output
    db.session.rollback()

    seed.main([*SEED_ARGS, "--reset"])
    assert profiles() == original_profiles
    assert {model: len(values) for model, values in ids().items()} == {
        model: len(values) for model, values in original_ids.items()
    }
    db.session.expire_all()
    assert db.session.get(RehabPlan, real_id).goal == "Цель существующего плана"
    assert db.session.scalars(sa.select(AuditLog.action)).all() == ["existing.event"]


def test_seed_booking_batch_keeps_nonconflicting_rows_in_postgresql(seed_app):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("Ограничение btree_gist проверяется в PostgreSQL.")
    seed.main(SEED_ARGS)
    original = db.session.scalar(sa.select(EquipmentBooking).limit(1))
    slot = {
        "equipment_id": original.equipment_id, "patient_id": original.patient_id,
        "booked_by_id": original.booked_by_id, "starts_at": original.starts_at, "ends_at": original.ends_at,
    }
    starts = seed.timestamp(AS_OF + timedelta(days=180), 9)
    free = {**slot, "starts_at": starts, "ends_at": starts + (original.ends_at - original.starts_at)}
    assert seed.insert_bookings([slot, free]) == 1
    db.session.commit()
    assert db.session.scalar(sa.select(sa.func.count()).select_from(EquipmentBooking).where(
        EquipmentBooking.equipment_id == slot["equipment_id"], EquipmentBooking.starts_at == free["starts_at"],
    )) == 1


def test_seed_rejects_small_runs_and_production(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("APP_ENV", "development")
    (tmp_path / ".env").write_text("APP_ENV=production\n", encoding="utf-8")
    with pytest.raises(SystemExit) as invalid_size:
        seed.main(["--plans", "50"])
    assert invalid_size.value.code == 2 and "--allow-small" in capsys.readouterr().err
    with pytest.raises(SystemExit) as production:
        seed.main(SEED_ARGS)
    assert production.value.code == 2 and "production" in capsys.readouterr().err
