from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe

from flask import current_app, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import bcrypt, db, login_manager
from app.models import LoginAttempt, Patient, Role, Session, User
from app.services.audit import record_event
from config import DEMO_ACCOUNT_SUFFIX


SESSION_TOKEN = "auth_token"
SESSION_DURATION = timedelta(hours=8)
LOGIN_WINDOW = timedelta(minutes=15)
USERNAME_LIMIT = 5
IP_LIMIT = 20


def _find_user(username, *, lock=False):
    query = select(User).where(User.username == username)
    if lock:
        query = query.with_for_update()
    return db.session.scalar(query)


def get_or_create_role(name):
    query = select(Role).where(Role.name == name)
    role = db.session.scalar(query)
    if role is not None:
        return role
    try:
        with db.session.begin_nested():
            role = Role(name=name)
            db.session.add(role)
            db.session.flush()
    except IntegrityError:
        role = db.session.scalar(query)
        if role is None:
            raise
    return role


def register_patient(username, password, full_name, birth_date, *, phone=None):
    if _find_user(username) is not None:
        return False
    user = User(
        username=username,
        password_hash=bcrypt.generate_password_hash(password).decode("ascii"),
        role=get_or_create_role("patient"),
    )
    db.session.add(Patient(user=user, full_name=full_name, birth_date=birth_date, phone=phone))
    try:
        db.session.flush()
        record_event("patient.registered", actor_id=user.id, target_type="patient", target_id=user.patient.id)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if _find_user(username) is None:
            raise
        return False
    return True


def _token_hash(token):
    return sha256(token.encode("ascii")).hexdigest()


def _lock_attempt_buckets(username, ip_address):
    if db.session.get_bind().dialect.name != "postgresql":
        return
    buckets = [f"rehab-login-user:{username}"]
    if ip_address:
        buckets.append(f"rehab-login-ip:{ip_address}")
    keys = sorted({int.from_bytes(sha256(bucket.encode()).digest()[:8], "big", signed=True)
                   for bucket in buckets})
    for key in keys:
        db.session.execute(select(func.pg_advisory_xact_lock(key)))


def _failure_count(since, identity):
    return db.session.scalar(select(func.count()).select_from(LoginAttempt).where(
        LoginAttempt.succeeded.is_(False), LoginAttempt.attempted_at > since, identity,
    ))


def _login_allowed(user):
    return user.is_active and not (
        current_app.config["PRODUCTION"] and user.username.lower().endswith(DEMO_ACCOUNT_SUFFIX)
    )


def authenticate(username, password, ip_address):
    _lock_attempt_buckets(username, ip_address)
    now = datetime.now(timezone.utc)
    since = now - LOGIN_WINDOW
    user = _find_user(username, lock=True)
    limited = _failure_count(since, LoginAttempt.username == username) >= USERNAME_LIMIT
    if ip_address and not limited:
        limited = _failure_count(since, LoginAttempt.ip_address == ip_address) >= IP_LIMIT
    if limited:
        record_event("auth.login_blocked", actor_id=user.id if user else None,
                     target_type="user", target_id=user.id if user else None, succeeded=False)
        db.session.commit()
        return None, None, True

    accepted = bool(
        user and _login_allowed(user) and bcrypt.check_password_hash(user.password_hash, password)
    )
    db.session.add(LoginAttempt(
        username=username, user=user, ip_address=ip_address, attempted_at=now, succeeded=accepted,
    ))
    token = None
    if accepted:
        token = token_urlsafe(32)
        db.session.add(Session(
            user=user, token_hash=_token_hash(token),
            created_at=now, expires_at=now + SESSION_DURATION,
        ))
    record_event("auth.login", actor_id=user.id if accepted else None,
                 target_type="user", target_id=user.id if user else None, succeeded=accepted)
    db.session.commit()
    return user if accepted else None, token, False


def _current_session(user_id):
    token = session.get(SESSION_TOKEN)
    if token is None:
        return None
    return db.session.scalar(select(Session).where(
        Session.user_id == user_id,
        Session.token_hash == _token_hash(token),
        Session.revoked_at.is_(None),
        Session.expires_at > func.now(),
    ))


@login_manager.user_loader
def load_user(user_id):
    record = _current_session(int(user_id))
    if record is not None and _login_allowed(record.user):
        return record.user
    return None


def revoke_session(user_id):
    record = _current_session(user_id)
    if record is not None:
        record.revoked_at = datetime.now(timezone.utc)
    record_event("auth.logout", actor_id=user_id, target_type="user_session",
                 target_id=record.id if record is not None else None)
    db.session.commit()
