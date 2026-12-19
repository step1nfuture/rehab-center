from datetime import date, datetime, time, timedelta, timezone

from flask import redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app import db, login_manager
from app.models import AuditLog, User


AUDIT_TIMEZONE = timezone(timedelta(hours=3))


def audit_actions():
    return select(AuditLog.action).distinct().order_by(AuditLog.action)


def audit_entries(*, action=None, date_from=None, date_to=None):
    query = select(AuditLog).options(
        joinedload(AuditLog.actor).load_only(User.username, raiseload=True),
    ).order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
    if action:
        query = query.where(AuditLog.action == action)
    if date_from and date_from != date.min:
        start = datetime.combine(date_from, time.min, tzinfo=AUDIT_TIMEZONE).astimezone(timezone.utc)
        query = query.where(AuditLog.occurred_at >= start)
    if date_to:
        end = datetime.combine(date_to, time.max, tzinfo=AUDIT_TIMEZONE).astimezone(timezone.utc)
        query = query.where(AuditLog.occurred_at <= end)
    return query


def display_audit_time(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(AUDIT_TIMEZONE).strftime("%d.%m.%Y %H:%M:%S")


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
        message = "Доступ запрещён." if error.code == 403 else "Форма устарела или запрос некорректен. Обновите страницу."
        return render_template("error.html", code=error.code, message=message), error.code
