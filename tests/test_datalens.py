import csv
import re
from datetime import date, datetime, timedelta

import sqlalchemy as sa
from cryptography.fernet import Fernet
from flask_migrate import upgrade

from app import create_app, db
from app.models import Equipment, EquipmentBooking, Patient, PlanItem, ProgressRecord, RehabPlan, RehabRequest, Role, User
from app.models.types import EncryptedString
from app.services.equipment import BOOKING_TIMEZONE


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        return reader.fieldnames, list(reader)


def test_datalens_exports_only_allowed_fields_without_decrypting(tmp_path, monkeypatch):
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "FERNET_KEY": Fernet.generate_key().decode(),
        "DATALENS_SALT": "synthetic-export-test-key",
    })
    private_patient = {
        "full_name": "ФИО Даталенс Тестович",
        "birth_date": date(1973, 10, 21),
        "phone": "+7 999 123-45-67",
        "passport": "99 99 987654",
        "snils": "123-456-789 01",
        "diagnosis": "Контрольный диагноз с персональными данными",
    }
    reason = "Контрольная причина обращения"
    comment = "Конфиденциальный комментарий"
    username = "private-therapist-username"
    goal = "Приватная цель плана"
    title = "Приватный заголовок назначения"
    machine_name = "Инвентарное название тренажёра"
    with app.app_context():
        upgrade()
        therapist = User(id=101, username=username, password_hash="internal-password-hash", role=Role(name="therapist"))
        patient = Patient(id=101, **private_patient)
        other_patient = Patient(id=102, full_name="Другой тестовый пациент", birth_date=date(1985, 6, 12))
        request = RehabRequest(patient=patient, therapist=therapist, reason=reason, status="completed")
        start = date(2026, 12, 3)
        plan = RehabPlan(id=201, patient=patient, rehabilitologist=therapist, rehab_request=request,
                         goal=goal, start_date=start, end_date=date(2026, 12, 24), status="completed")
        draft = RehabPlan(id=202, patient=patient, rehabilitologist=therapist, goal=goal, start_date=start)
        other_plan = RehabPlan(id=203, patient=other_patient, rehabilitologist=therapist, goal=goal, start_date=start)
        equipment = Equipment(id=301, name=machine_name, equipment_type="Дорожка, реабилитационная",
                              inventory_number="PRIVATE-301", condition="available")
        appointment_day = date(2026, 12, 4)
        item = PlanItem(plan=plan, kind="exercise", title=title, equipment=equipment, scheduled_date=appointment_day,
                        status="completed", duration_minutes=45)
        missed = PlanItem(plan=plan, kind="procedure", title=title, scheduled_date=date(2026, 12, 5),
                          status="missed", duration_minutes=15)
        starts_at = datetime(2026, 12, 4, 10, 0, tzinfo=BOOKING_TIMEZONE)
        booking = EquipmentBooking(equipment=equipment, patient=patient, booked_by=therapist, starts_at=starts_at,
                                   ends_at=starts_at + timedelta(minutes=45))
        db.session.add_all((item, missed, booking, draft, other_plan,
                            ProgressRecord(plan=plan, metrics={"private_metric": 123}, comment=comment),
                            ProgressRecord(plan=plan, metrics={"private_metric": 456}, comment=comment)))
        db.session.commit()
        encrypted = [
            db.session.scalar(sa.select(sa.cast(column, sa.Text)).where(column.is_not(None)).limit(1))
            for column in (Patient.phone, Patient.passport, Patient.snils, Patient.diagnosis,
                           RehabRequest.reason, ProgressRecord.comment)
        ]
        engine = db.engine

    def forbid_decryption():
        raise AssertionError("Экспорт обратился к зашифрованному полю.")

    app.config["FERNET_KEY"] = None
    monkeypatch.setattr(EncryptedString, "_fernet", staticmethod(forbid_decryption))
    statements = []

    def capture_sql(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    out = tmp_path / "custom-output"
    sa.event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        runner = app.test_cli_runner()
        result = runner.invoke(args=["export-datalens", "--out", str(out)])
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture_sql)
    assert result.exit_code == 0, (result.output, result.exception)
    assert len(statements) == 3
    assert not re.search(
        r"\b(full_name|birth_date|phone|passport|snils|diagnosis|reason|comment|username|password_hash|"
        r"goal|title|metrics|inventory_number|patients|users|rehab_requests)\b",
        " ".join(statements), flags=re.IGNORECASE,
    )
    assert {path.name for path in out.iterdir()} == {"plans.csv", "sessions.csv", "bookings.csv"}
    for path in out.iterdir():
        contents = path.read_text(encoding="utf-8")
        for value in (*private_patient.values(), *encrypted, reason, comment, username, goal, title, machine_name,
                      "internal-password-hash", "private_metric", "PRIVATE-301", app.config["DATALENS_SALT"]):
            assert str(value) not in contents
        assert "gAAAAA" not in contents

    headers, plans = read_csv(out / "plans.csv")
    assert headers == [
        "plan_id", "patient_pseudo_id", "therapist_pseudo_id", "status", "start_date", "end_date",
        "start_month", "duration_days", "item_count", "completion_rate", "has_progress",
    ]
    complete, open_draft, another = plans
    assert complete["plan_id"] == "201"
    assert complete["status"] == "completed"
    assert complete["start_date"] == "2026-12-03" and complete["end_date"] == "2026-12-24"
    assert complete["start_month"] == "2026-12-01" and complete["duration_days"] == "21"
    assert complete["item_count"] == "2" and complete["completion_rate"] == "0.5"
    assert complete["has_progress"] == "1"
    assert open_draft["end_date"] == open_draft["duration_days"] == open_draft["completion_rate"] == ""
    assert open_draft["item_count"] == open_draft["has_progress"] == "0"
    patient_pseudo = complete["patient_pseudo_id"]
    therapist_pseudo = complete["therapist_pseudo_id"]
    assert all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in (patient_pseudo, therapist_pseudo))
    assert patient_pseudo != therapist_pseudo  # Both source IDs are 101.
    assert patient_pseudo == open_draft["patient_pseudo_id"] != another["patient_pseudo_id"]
    assert therapist_pseudo == open_draft["therapist_pseudo_id"] == another["therapist_pseudo_id"]

    headers, sessions = read_csv(out / "sessions.csv")
    assert headers == ["plan_id", "scheduled_date", "kind", "equipment_type", "status"]
    assert sessions == [
        {"plan_id": "201", "scheduled_date": "2026-12-04", "kind": "exercise",
         "equipment_type": "Дорожка, реабилитационная", "status": "completed"},
        {"plan_id": "201", "scheduled_date": "2026-12-05", "kind": "procedure",
         "equipment_type": "", "status": "missed"},
    ]
    headers, bookings = read_csv(out / "bookings.csv")
    assert headers == ["equipment_id", "equipment_type", "starts_at", "duration_hours", "equipment_status"]
    assert bookings == [
        {"equipment_id": "301", "equipment_type": "Дорожка, реабилитационная", "starts_at": "2026-12-04T07:00:00+00:00",
         "duration_hours": "0.75", "equipment_status": "available"},
    ]

    monkeypatch.chdir(tmp_path)
    assert runner.invoke(args=["export-datalens"]).exit_code == 0
    assert read_csv(tmp_path / "exports" / "plans.csv")[1] == plans
    app.config["DATALENS_SALT"] = "another-synthetic-export-test-key"
    assert runner.invoke(args=["export-datalens"]).exit_code == 0
    new_complete = read_csv(tmp_path / "exports" / "plans.csv")[1][0]
    assert new_complete["patient_pseudo_id"] != patient_pseudo
    assert new_complete["therapist_pseudo_id"] != therapist_pseudo


def test_datalens_requires_configured_salt(tmp_path):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "DATALENS_SALT": None})
    out = tmp_path / "missing-key"
    result = app.test_cli_runner().invoke(args=["export-datalens", "--out", str(out)])
    assert result.exit_code == 1
    assert "DATALENS_SALT" in result.output
    assert not out.exists()
