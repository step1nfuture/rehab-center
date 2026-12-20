from datetime import datetime
from unittest.mock import MagicMock

from cryptography.fernet import Fernet
from flask_migrate import upgrade
import pytest
from sqlalchemy import select

from app import bcrypt, create_app, db
from app.models import User
from app.services.auth import _login_allowed
from app.services.equipment import BOOKING_TIMEZONE
from scripts import setup_demo
from scripts.seed import DEMO_PASSWORD, seed_database


def test_new_database_creates_unique_local_settings(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(setup_demo.psycopg2, "connect", connect)
    config = setup_demo.new_database("test-postgres-password")
    assert setup_demo.is_demo_url(config["DATABASE_URL"])
    assert config["REHAB_DEMO_SETUP"] == "1"
    assert "test-postgres-password" not in str(config)
    assert config["SESSION_COOKIE_SECURE"] == "false"
    Fernet(config["FERNET_KEY"])
    assert connect.call_count == 2
    assert not setup_demo.is_demo_url("postgresql+psycopg2://real:pass@127.0.0.1:5432/real")
    assert not setup_demo.is_demo_url(config["DATABASE_URL"].replace("127.0.0.1", "remote.example"))


def test_setup_does_not_replace_existing_configuration(monkeypatch, tmp_path):
    file = tmp_path / ".env"
    original = "DATABASE_URL=existing_database\n"
    file.write_text(original, encoding="utf-8")
    monkeypatch.setattr(setup_demo, "ENV_FILE", file)
    monkeypatch.setattr(setup_demo, "production_enabled", lambda: False)
    monkeypatch.setattr(setup_demo.sys, "argv", ["setup_demo.py"])
    with pytest.raises(SystemExit) as failure:
        setup_demo.main()
    assert failure.value.code != 0
    assert file.read_text(encoding="utf-8") == original


def test_demo_accounts_and_displayed_logins(capsys):
    app = create_app({
        "TESTING": True, "PRODUCTION": False, "SECRET_KEY": "test-key",
        "FERNET_KEY": Fernet.generate_key().decode(),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "BCRYPT_LOG_ROUNDS": 4,
        "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        upgrade()
        seed_database(10, 42, datetime.now(BOOKING_TIMEZONE).date())
        setup_demo.create_demo_admin()
        setup_demo.create_demo_admin()
        admin = db.session.execute(select(User).where(User.username == setup_demo.ADMIN_LOGIN)).scalar_one()
        assert admin.role.name == "admin"
        assert bcrypt.check_password_hash(admin.password_hash, DEMO_PASSWORD)
        assert _login_allowed(admin)
        setup_demo.show_accounts()
        output = capsys.readouterr().out
        assert setup_demo.ADMIN_LOGIN in output and "Пациент с действующим планом" in output
        assert "Его реабилитолог" in output
        app.config["PRODUCTION"] = True
        assert not _login_allowed(admin)
