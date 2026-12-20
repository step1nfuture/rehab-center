"""Prepare an isolated local demonstration database on an installed PostgreSQL."""

import argparse
from datetime import datetime
from getpass import getpass
import os
from pathlib import Path
import secrets
import sys
import re

from cryptography.fernet import Fernet
from dotenv import dotenv_values
from flask_migrate import upgrade
import psycopg2
from psycopg2 import sql
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import bcrypt, create_app, db
from app.models import Patient, RehabPlan, User
from app.services.audit import record_event
from app.services.auth import get_or_create_role
from app.services.equipment import BOOKING_TIMEZONE
from config import production_enabled
from scripts.seed import DEMO_PASSWORD, seed_database


ADMIN_LOGIN = "rehab-admin@seed.local"
ENV_FILE = ROOT / ".env"


def new_database(password, port=5432):
    """Create a new randomly named database and a restricted application role."""
    suffix = secrets.token_hex(4)
    name = f"rehab_demo_{suffix}"
    role = f"{name}_app"
    app_password = secrets.token_hex(24)
    settings = dict(host="127.0.0.1", port=port, user="postgres",
                    password=password, connect_timeout=5)

    connection = psycopg2.connect(dbname="postgres", **settings)
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(role)),
                           (app_password,))
            cursor.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(name), sql.Identifier(role)))
    finally:
        connection.close()

    connection = psycopg2.connect(dbname=name, **settings)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    finally:
        connection.close()

    return {
        "REHAB_DEMO_SETUP": "1",
        "DATABASE_URL": f"postgresql+psycopg2://{role}:{app_password}@127.0.0.1:{port}/{name}",
        "SECRET_KEY": secrets.token_hex(32),
        "FERNET_KEY": Fernet.generate_key().decode("ascii"),
        "DATALENS_SALT": secrets.token_hex(32),
        "APP_ENV": "development",
        "SESSION_COOKIE_SECURE": "false",
    }


def create_demo_admin():
    if db.session.scalar(select(User.id).where(User.username == ADMIN_LOGIN)) is not None:
        return
    user = User(username=ADMIN_LOGIN,
                password_hash=bcrypt.generate_password_hash(DEMO_PASSWORD).decode("ascii"),
                role=get_or_create_role("admin"))
    db.session.add(user)
    db.session.flush()
    record_event("staff.created", target_type="user", target_id=user.id)
    db.session.commit()


def is_demo_url(value):
    try:
        url = make_url(value or "")
    except (ArgumentError, ValueError):
        return False
    name = url.database or ""
    return bool(re.fullmatch(r"rehab_demo_[0-9a-f]{8}", name) and
                url.drivername == "postgresql+psycopg2" and url.host == "127.0.0.1" and
                url.port is not None and 1 <= url.port <= 65535 and url.username == f"{name}_app")


def show_accounts():
    query = select(User.username, RehabPlan.rehabilitologist_id).select_from(User).join(
        Patient, Patient.user_id == User.id
    ).join(RehabPlan, RehabPlan.patient_id == Patient.id).where(
        User.username.endswith("@seed.local"), RehabPlan.status == "active"
    ).order_by(User.id)
    patient = db.session.execute(query).first()
    print(f"Администратор: {ADMIN_LOGIN}")
    if patient:
        doctor = db.session.get(User, patient.rehabilitologist_id)
        print(f"Пациент с действующим планом: {patient.username}")
        print(f"Его реабилитолог: {doctor.username}")
    print(f"Пароль для всех демо-аккаунтов: {DEMO_PASSWORD}")
    print("Откройте http://127.0.0.1:5000/ после запуска приложения.")


def main():
    parser = argparse.ArgumentParser(description="Настройка локальной учебной базы.")
    parser.add_argument("--plans", type=int, default=5000, help="Количество учебных планов (по умолчанию 5000).")
    parser.add_argument("--port", type=int, default=5432, help="Порт PostgreSQL (по умолчанию 5432).")
    args = parser.parse_args()
    if not 1 <= args.plans <= 5000:
        parser.error("--plans должен быть от 1 до 5000.")
    if not 1 <= args.port <= 65535:
        parser.error("--port должен быть от 1 до 65535.")
    if production_enabled():
        parser.error("Настройка демонстрации запрещена в режиме production.")
    if ENV_FILE.exists():
        settings = dotenv_values(ENV_FILE)
        if settings.get("REHAB_DEMO_SETUP") != "1":
            parser.error("Уже есть рабочий .env. Он не будет изменён. Для демонстрации распакуйте проект в новую папку.")
        if not is_demo_url(settings.get("DATABASE_URL")):
            parser.error("В .env нет ожидаемого адреса учебной базы.")
        print("Используется ранее созданная учебная база.")
    else:
        print("Введите пароль пользователя postgres, заданный при установке PostgreSQL.")
        try:
            settings = new_database(getpass("Пароль PostgreSQL: "), args.port)
        except psycopg2.Error as error:
            parser.exit(1, f"Не удалось подготовить PostgreSQL ({type(error).__name__}). Проверьте запуск сервера, порт {args.port} и пароль postgres.\n")
        # Exclusive creation: never overwrite existing configuration or its keys.
        with ENV_FILE.open("x", encoding="utf-8") as file:
            file.writelines(f"{key}={value}\n" for key, value in settings.items())
    os.environ.update({key: value for key, value in settings.items() if value is not None})
    app = create_app()
    if app.config["PRODUCTION"]:
        parser.error("Настройка демонстрации запрещена в режиме production.")
    with app.app_context():
        upgrade(directory=str(ROOT / "migrations"))
        seed_database(args.plans, 42, datetime.now(BOOKING_TIMEZONE).date())
        create_demo_admin()
        show_accounts()


if __name__ == "__main__":
    main()
