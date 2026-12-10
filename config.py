import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv


ENV_FILE = Path(__file__).with_name(".env")
DEMO_ACCOUNT_SUFFIX = "@seed.local"


def production_enabled():
    for source in (dotenv_values(ENV_FILE), os.environ):
        if any((source.get(key) or "").strip().lower() in {"prod", "production"}
               for key in ("APP_ENV", "FLASK_ENV", "ENVIRONMENT", "PRODUCTION")):
            return True
        if (source.get("PRODUCTION") or "").strip().lower() in {"1", "true", "yes", "on"}:
            return True
    return False


def load_config():
    load_dotenv(ENV_FILE)
    return {
        "PRODUCTION": production_enabled(),
        "SECRET_KEY": os.getenv("SECRET_KEY"),
        "SQLALCHEMY_DATABASE_URI": os.getenv("DATABASE_URL"),
        "FERNET_KEY": os.getenv("FERNET_KEY"),
        "DATALENS_SALT": os.getenv("DATALENS_SALT"),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": os.getenv("SESSION_COOKIE_SECURE", "true").lower() == "true",
    }
