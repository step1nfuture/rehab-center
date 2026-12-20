from flask import Flask, abort, render_template, request
from flask_bcrypt import Bcrypt
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import MetaData
from sqlalchemy.exc import SQLAlchemyError
from cryptography.fernet import Fernet

from config import load_config


db = SQLAlchemy(metadata=MetaData(naming_convention={
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}))
migrate = Migrate()
bcrypt = Bcrypt()
csrf = CSRFProtect()
login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = None


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(load_config())
    if test_config is not None:
        app.config.update(test_config)
    if not app.config["SQLALCHEMY_DATABASE_URI"]:
        raise RuntimeError("Укажите DATABASE_URL в .env.")
    if not app.testing:
        if not app.config["SECRET_KEY"]:
            raise RuntimeError("Укажите SECRET_KEY в .env.")
        try:
            Fernet(app.config["FERNET_KEY"] or "")
        except (ValueError, TypeError):
            raise RuntimeError("Укажите корректный FERNET_KEY в .env.") from None
    app.config.setdefault("MAX_FORM_MEMORY_SIZE", 128 * 1024)
    if app.config["MAX_CONTENT_LENGTH"] is None:
        app.config["MAX_CONTENT_LENGTH"] = 128 * 1024

    if app.config["PRODUCTION"]:
        app.config["SESSION_COOKIE_SECURE"] = True
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        **app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {}), "hide_parameters": True,
    }

    db.init_app(app)
    bcrypt.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    from app import models
    from app.blueprints import register_blueprints
    from app.cli import create_admin, create_staff, create_therapist, export_datalens
    from app.services.audit import register_audit_handlers

    migrate.init_app(app, db)
    register_blueprints(app)
    register_audit_handlers(app)
    app.cli.add_command(create_staff)
    app.cli.add_command(create_admin)
    app.cli.add_command(create_therapist)
    app.cli.add_command(export_datalens)

    @app.before_request
    def reject_malformed_paths():
        if "\\" in request.path or "//" in request.path:
            abort(404)

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store, private"
        if app.config["PRODUCTION"]:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(405)
    @app.errorhandler(409)
    @app.errorhandler(413)
    def http_error(error):
        return render_template("error.html", code=error.code, message=error.description), error.code

    @app.errorhandler(SQLAlchemyError)
    def database_error(error):
        db.session.rollback()
        app.logger.error("Ошибка БД в HTTP-запросе (%s)", type(error).__name__)
        return "Внутренняя ошибка сервера.", 500

    @app.get("/")
    def index():
        return render_template("index.html")

    return app
