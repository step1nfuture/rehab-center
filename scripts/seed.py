"""Populate a migrated development database with synthetic rehabilitation records."""

import argparse
import random
import sys
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

import sqlalchemy as sa
from faker import Faker
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from app import create_app, db
from app.models import (
    Equipment, EquipmentBooking, LoginAttempt, Patient, PlanItem, ProgressRecord,
    RehabPlan, RehabRequest, Role, Session, User,
)
from app.services.equipment import BOOKING_TIMEZONE
from config import DEMO_ACCOUNT_SUFFIX, production_enabled

BATCH_SIZE = 500
DOMAIN = DEMO_ACCOUNT_SUFFIX
DEMO_PASSWORD = "RehabDemo-2026!"
PASSWORD_HASH = "$2b$12$mIjnHz4ysPmIKGo9xVpNaOiSSoebnEjsoF1cAS4Qrms65Rl6o/lf6"
SEED_LOCK = 0x5245484142534545  # PostgreSQL advisory lock reserved for this script.

# Diagnosis, reason, goal, exercises with optional equipment, and a procedure.
PROGRAMS = (
    (
        "Гонартроз коленного сустава",
        "Боль в колене при подъёме по лестнице",
        "Увеличить объём движений колена и переносимость ходьбы",
        (("Разгибание колена сидя", None), ("Педалирование с малой нагрузкой", "bike")),
        "Контроль объёма движений колена",
    ),
    (
        "Состояние после перелома лодыжки",
        "Скованность голеностопа после снятия гипса",
        "Восстановить опору на стопу и устойчивость при ходьбе",
        (("Перенос веса с ноги на ногу", "balance"), ("Ходьба в спокойном темпе", "treadmill")),
        "Оценка походки",
    ),
    (
        "Хроническая неспецифическая боль в пояснице",
        "Боль в пояснице при длительном сидении",
        "Повысить выносливость мышц туловища",
        (("Ягодичный мост", None), ("Ходьба в спокойном темпе", "treadmill")),
        "Оценка подвижности поясницы",
    ),
    (
        "Состояние после травмы плечевого сустава",
        "Трудно поднимать руку после травмы",
        "Восстановить подвижность плечевого сустава",
        (("Скольжение рукой по стене", None), ("Тяга блока с малым сопротивлением", "pulley")),
        "Контроль объёма движений плеча",
    ),
)
EQUIPMENT_TYPES = {
    "bike": "Велотренажёр",
    "balance": "Балансировочная платформа",
    "treadmill": "Беговая дорожка",
    "pulley": "Блочный тренажёр",
}
EQUIPMENT_NUMBERS = tuple(f"SEED-RC-{number:02}" for number in range(1, 21))
THERAPISTS = tuple(f"rehab-therapist-{number:02}{DOMAIN}" for number in range(1, 11))
PLAN_STATUSES = ("completed",) * 6 + ("active",) * 3 + ("draft",)
SLOT_LENGTH = timedelta(minutes=30)
SLOTS_PER_DAY = 16


@contextmanager
def seed_lock():
    if db.engine.dialect.name != "postgresql":
        yield
        return
    # Keep the lock across batch commits on a dedicated connection.
    with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(sa.select(sa.func.pg_advisory_lock(SEED_LOCK)))
        try:
            yield
        finally:
            db.session.rollback()
            connection.execute(sa.select(sa.func.pg_advisory_unlock(SEED_LOCK)))


def reset_seed_data():
    users = sa.select(User.id).where(User.username.ilike(f"%{DOMAIN}"))
    patients = sa.select(Patient.id).where(Patient.user_id.in_(users))
    plans = sa.select(RehabPlan.id).where(RehabPlan.patient_id.in_(patients))
    for model, condition in (
        (EquipmentBooking, EquipmentBooking.patient_id.in_(patients)),
        (ProgressRecord, ProgressRecord.plan_id.in_(plans)),
        (PlanItem, PlanItem.plan_id.in_(plans)),
        (RehabPlan, RehabPlan.patient_id.in_(patients)),
        (RehabRequest, RehabRequest.patient_id.in_(patients)),
        (Patient, Patient.user_id.in_(users)),
        (Session, Session.user_id.in_(users)),
        (LoginAttempt, LoginAttempt.username.ilike(f"%{DOMAIN}") | LoginAttempt.user_id.in_(users)),
        (User, User.username.ilike(f"%{DOMAIN}")),
        (Equipment, Equipment.inventory_number.in_(EQUIPMENT_NUMBERS)
         & ~Equipment.plan_items.any() & ~Equipment.bookings.any()),
    ):
        db.session.execute(sa.delete(model).where(condition).execution_options(synchronize_session=False))


def insert_rows(model, rows, key=None):
    if not rows:
        return {}
    statement = sa.insert(model)
    if key is None:
        db.session.execute(statement, rows)
        return {}
    return dict(db.session.execute(statement.returning(key, model.id), rows).all())


def prepare_catalog(today):
    roles = dict(db.session.execute(sa.select(Role.name, Role.id)).all())
    roles.update(insert_rows(Role, [{"name": name} for name in ("patient", "therapist")
                                   if name not in roles], Role.name))
    therapists = dict(db.session.execute(
        sa.select(User.username, User.id).where(User.username.in_(THERAPISTS))
    ).all())
    therapists.update(insert_rows(User, [
        {"username": username, "role_id": roles["therapist"], "password_hash": PASSWORD_HASH}
        for username in THERAPISTS if username not in therapists
    ], User.username))
    existing_numbers = set(db.session.scalars(sa.select(Equipment.inventory_number).where(
        Equipment.inventory_number.in_(EQUIPMENT_NUMBERS),
    )))
    equipment_rows = []
    for index, number in enumerate(EQUIPMENT_NUMBERS):
        if number in existing_numbers:
            continue
        kind = tuple(EQUIPMENT_TYPES)[index % len(EQUIPMENT_TYPES)]
        condition = "available"
        if index >= 16:
            condition = "maintenance" if index < 18 else "out_of_service"
        equipment_rows.append({
            "inventory_number": number, "equipment_type": kind,
            "name": f"{EQUIPMENT_TYPES[kind]} № {index + 1}",
            "condition": condition,
            "maintenance_date": today - timedelta(days=14 + index * 3),
        })
    insert_rows(Equipment, equipment_rows)
    db.session.commit()
    return roles["patient"], [therapists[username] for username in THERAPISTS]


def timestamp(day, hour):
    return datetime.combine(day, time(hour), tzinfo=BOOKING_TIMEZONE)


def patient_profile(fake, rng, today, diagnosis):
    # Keep the format of identifiers while drawing their values from synthetic ranges.
    digits = [rng.randrange(10) for _ in range(9)]
    check = sum(digit * weight for digit, weight in zip(digits, range(9, 0, -1))) % 101 % 100
    snils = "".join(map(str, digits))
    return {
        "full_name": fake.name(),
        "birth_date": today - timedelta(days=rng.randint(19 * 365, 83 * 365)),
        "phone": f"+7 900 {rng.randrange(1000):03}-{rng.randrange(100):02}-{rng.randrange(100):02}",
        "passport": f"99 {rng.randrange(100):02} {rng.randrange(1000000):06}",
        "snils": f"{snils[:3]}-{snils[3:6]}-{snils[6:]} {check:02}",
        "diagnosis": diagnosis,
    }


def appointments(rng, status, today, start, duration, exercises, procedure):
    count = 2 + duration // 14
    offsets = [1, *sorted(rng.sample(range(2, duration - 1), count - 2)), duration - 1]
    for index, offset in enumerate(offsets):
        day = start + timedelta(days=offset)
        item_status = "scheduled"
        if status != "draft" and day < today:
            item_status = "missed" if index and rng.random() < 0.08 else "completed"
        title, kind = (procedure, None) if index == 0 else rng.choice(exercises)
        yield {
            "kind": "procedure" if index == 0 else "exercise", "title": title,
            "scheduled_date": day, "status": item_status, "duration_minutes": rng.choice((20, 25, 30)),
        }, kind


def generate_case(number, status, rng, fake, today, therapists):
    diagnosis, reason, goal, exercises, procedure = rng.choice(PROGRAMS)
    duration = 7 * rng.randint(2, 12)
    if status == "completed":
        start = today - timedelta(days=rng.randint(duration + 1, 358))
    elif status == "active":
        start = today - timedelta(days=rng.randint(2, duration - 2))
    else:
        start = today + timedelta(days=rng.randint(1, 14))
    end = start + timedelta(days=duration)
    therapist_id = rng.choices(therapists, weights=(15, 14, 12, 11, 10, 9, 9, 8, 7, 5))[0]
    profile = patient_profile(fake, rng, today, diagnosis)
    request = {
        "assigned_therapist_id": therapist_id, "reason": reason,
        "status": "completed" if status == "completed" else "in_progress",
        "created_at": timestamp(min(today - timedelta(days=1), start - timedelta(days=rng.randint(1, 7))), 9),
    }
    plan = {
        "rehabilitologist_id": therapist_id, "goal": goal, "status": status,
        "start_date": start, "end_date": end,
    }
    items = list(appointments(rng, status, today, start, duration, exercises, procedure))
    progress = []
    if status == "completed":
        pain, mobility = rng.randint(4, 8), rng.randint(30, 60)
        progress = [
            {"recorded_at": timestamp(start + timedelta(days=1), 17),
             "metrics": {"pain_score": pain, "mobility_pct": mobility},
             "comment": "Зафиксированы исходные показатели."},
            {"recorded_at": timestamp(end, 17),
             "metrics": {"pain_score": pain - rng.randint(2, 4), "mobility_pct": mobility + rng.randint(12, 27)},
             "comment": "Подвижность улучшилась, боль при нагрузке уменьшилась."},
        ]
    return f"rehab-patient-{number:06}{DOMAIN}", profile, request, plan, items, progress


def available_equipment():
    catalog = defaultdict(list)
    rows = db.session.execute(sa.select(Equipment.id, Equipment.equipment_type).where(
        Equipment.inventory_number.in_(EQUIPMENT_NUMBERS), Equipment.condition == "available",
    ).order_by(Equipment.inventory_number).with_for_update())
    for equipment_id, kind in rows:
        catalog[kind].append(equipment_id)
    return catalog


def occupied_slots(catalog):
    occupied = defaultdict(list)
    ids = [equipment_id for ids in catalog.values() for equipment_id in ids]
    for equipment_id, starts, ends in db.session.execute(sa.select(
        EquipmentBooking.equipment_id, EquipmentBooking.starts_at, EquipmentBooking.ends_at,
    ).where(EquipmentBooking.equipment_id.in_(ids))):
        if starts.tzinfo is None:  # SQLite test databases store local timestamps.
            starts, ends = starts.replace(tzinfo=BOOKING_TIMEZONE), ends.replace(tzinfo=BOOKING_TIMEZONE)
        day = starts.astimezone(BOOKING_TIMEZONE).date()
        while day <= ends.astimezone(BOOKING_TIMEZONE).date():
            occupied[equipment_id, day].append((starts, ends))
            day += timedelta(days=1)
    return occupied


def reserve_slot(equipment_ids, item, occupied, rng):
    day = item["scheduled_date"]
    if day.weekday() == 6:
        return None
    closing = 15 if day.weekday() == 5 else 20
    slots = [(equipment_id, slot) for equipment_id in equipment_ids for slot in range(SLOTS_PER_DAY)]
    rng.shuffle(slots)
    for equipment_id, slot in slots:
        starts = timestamp(day, 9) + SLOT_LENGTH * slot
        ends = starts + timedelta(minutes=item["duration_minutes"])
        if ends > timestamp(day, closing):
            continue
        intervals = occupied[equipment_id, day]
        if all(starts >= other_end or ends <= other_start for other_start, other_end in intervals):
            intervals.append((starts, ends))
            return {"equipment_id": equipment_id, "starts_at": starts, "ends_at": ends}
    return None


def insert_bookings(bookings):
    if not bookings:
        return 0
    try:
        with db.session.begin_nested():
            insert_rows(EquipmentBooking, bookings)
        return 0
    except IntegrityError:
        # A conflicting insert rolls back to the savepoint without losing the batch.
        skipped = 0
        for booking in bookings:
            try:
                with db.session.begin_nested():
                    insert_rows(EquipmentBooking, [booking])
            except IntegrityError:
                skipped += 1
        return skipped


def insert_cases(cases, patient_role_id, seed):
    users = insert_rows(User, [
        {"username": username, "role_id": patient_role_id, "password_hash": PASSWORD_HASH}
        for username, *_ in cases
    ], User.username)
    patients = insert_rows(Patient, [
        {**profile, "user_id": users[username]} for username, profile, *_ in cases
    ], Patient.user_id)
    requests = insert_rows(RehabRequest, [
        {**request, "patient_id": patients[users[username]]} for username, _, request, *_ in cases
    ], RehabRequest.patient_id)
    patient_ids = {username: patients[user_id] for username, user_id in users.items()}
    plan_rows = []
    for username, _, _, plan, _, _ in cases:
        patient_id = patient_ids[username]
        plan_rows.append({**plan, "request_id": requests[patient_id], "patient_id": patient_id})
    plans = insert_rows(RehabPlan, plan_rows, RehabPlan.request_id)

    catalog = available_equipment()
    occupied = occupied_slots(catalog)
    items, progress, bookings = [], [], []
    skipped = 0
    for username, _, _, plan, case_items, case_progress in cases:
        rng = random.Random(f"{seed}:{username}")
        patient_id = patient_ids[username]
        plan_id = plans[requests[patient_id]]
        for item, equipment_type in case_items:
            equipment = catalog.get(equipment_type, [])
            if equipment:
                item["equipment_id"] = rng.choice(equipment)
                if plan["status"] != "draft" and item["status"] != "missed":
                    slot = reserve_slot(equipment, item, occupied, rng)
                    if slot is None:
                        skipped += 1
                    else:
                        item["equipment_id"] = slot["equipment_id"]
                        bookings.append({**slot, "patient_id": patient_id, "booked_by_id": plan["rehabilitologist_id"],
                                         "_item_index": len(items)})
            items.append({**item, "plan_id": plan_id})
        progress.extend({**record, "plan_id": plan_id} for record in case_progress)

    if items:
        item_ids = list(db.session.scalars(sa.insert(PlanItem).returning(PlanItem.id, sort_by_parameter_order=True), items))
        for booking in bookings:
            booking["plan_item_id"] = item_ids[booking.pop("_item_index")]
    insert_rows(ProgressRecord, progress)
    return skipped + insert_bookings(bookings)


def seed_database(plan_count, seed, today, *, reset=False):
    rng = random.Random(seed)
    fake = Faker("ru_RU")
    fake.seed_instance(seed)
    statuses = list(PLAN_STATUSES)
    rng.shuffle(statuses)

    with seed_lock():
        if reset:
            reset_seed_data()
        patient_role_id, therapists = prepare_catalog(today)
        existing = set(db.session.scalars(sa.select(User.username).where(User.username.ilike(f"%{DOMAIN}"))))
        inserted = skipped_slots = 0
        for first in range(1, plan_count + 1, BATCH_SIZE):
            last = min(first + BATCH_SIZE - 1, plan_count)
            cases = []
            for number in range(first, last + 1):
                # Advance both data generators even for existing cases, so extending a run
                # generates the same clinical data as a single run to that size.
                case = generate_case(number, statuses[(number - 1) % len(statuses)], rng, fake, today, therapists)
                if case[0] not in existing:
                    cases.append(case)
            if cases:
                skipped_slots += insert_cases(cases, patient_role_id, seed)
                db.session.commit()
                inserted += len(cases)
            print(f"Планы: {last}/{plan_count} обработано, {inserted} добавлено.", flush=True)

        print(f"Пропущено слотов тренажёров: {skipped_slots}.")
        for model in (RehabPlan, RehabRequest, PlanItem, ProgressRecord, EquipmentBooking):
            count = db.session.scalar(sa.select(sa.func.count()).select_from(model))
            print(f"{model.__tablename__}: {count}")
        print(f"Демо-пароль для аккаунтов {DOMAIN}: {DEMO_PASSWORD}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Сгенерировать синтетические данные центра реабилитации.")
    parser.add_argument("--plans", type=int, default=5000)
    parser.add_argument("--allow-small", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(BOOKING_TIMEZONE).date())
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args(argv)
    if args.plans < 1 or (args.plans < 5000 and not args.allow_small):
        parser.error("--plans должен быть не меньше 5000, либо от 1 с --allow-small.")
    if production_enabled():
        parser.error("Генератор отключён в режиме production.")

    with create_app().app_context():
        seed_database(args.plans, args.seed, args.as_of, reset=args.reset)


if __name__ == "__main__":
    main()
