from flask import redirect, request, url_for
from flask_login import current_user
from flask_wtf.csrf import CSRFError

from app import db, login_manager
from app.models import AuditLog


def record_event(action, *, actor_id=None, target_type=None, target_id=None, succeeded=True):
    db.session.add(AuditLog(
        actor_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        succeeded=succeeded,
    ))


def record_denial(target_type=None, target_id=None):
    if request.endpoint == "auth.login" and request.method == "POST":
        record_event("auth.login", target_type="user", succeeded=False)
    record_event(
        "access.denied",
        actor_id=current_user.id if current_user.is_authenticated else None,
        target_type=target_type or request.endpoint,
        target_id=target_id,
        succeeded=False,
    )
    db.session.commit()


@login_manager.unauthorized_handler
def audit_unauthorized():
    record_denial()
    return redirect(url_for("auth.login"))


def register_audit_handlers(app):
    @app.errorhandler(403)
    @app.errorhandler(CSRFError)
    def audit_access_error(error):
        record_denial()
        return error
