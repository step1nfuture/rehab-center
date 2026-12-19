from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import joinedload, load_only

from app import bcrypt, db
from app.models import Role, Session, User
from app.services.audit import record_event
from app.services.auth import get_or_create_role


ROLE_LABELS = {"patient": "Пациент", "therapist": "Реабилитолог", "admin": "Администратор"}


class AccountChangeError(Exception):
    pass


class AdministratorRequired(Exception):
    pass


def accounts():
    return select(User, User.patient.has().label("has_patient_profile")).options(
        load_only(User.username, User.therapist_name, User.is_active, raiseload=True),
        joinedload(User.role).load_only(Role.name, raiseload=True),
    ).order_by(User.username, User.id)


def lock_account_for_admin(user_id, actor_id):
    admin_role_id = db.session.scalar(select(Role.id).where(Role.name == "admin").with_for_update())
    actor_is_admin = db.session.scalar(select(User.id).where(
        User.id == actor_id, User.role_id == admin_role_id, User.is_active.is_(True),
    ))
    if actor_is_admin is None:
        raise AdministratorRequired
    return db.session.scalar(select(User).where(User.id == user_id).with_for_update())


def _ensure_other_admin(user):
    if user.is_active and user.role.name == "admin":
        another_admin = db.session.scalar(select(User.id).where(
            User.id != user.id, User.role_id == user.role_id, User.is_active.is_(True),
        ).limit(1))
        if another_admin is None:
            raise AccountChangeError("Последний активный администратор должен сохранить доступ.")


def _revoke_sessions(user_id):
    now = datetime.now(timezone.utc)
    db.session.execute(update(Session).where(
        Session.user_id == user_id, Session.revoked_at.is_(None), Session.expires_at > now,
    ).values(revoked_at=now))


def _save_change(action, user, actor_id):
    record_event(action, actor_id=actor_id, target_type="user", target_id=user.id)
    db.session.commit()


def change_active_status(user, actor_id, active):
    if not active:
        if user.id == actor_id:
            raise AccountChangeError("Нельзя заблокировать свою учётную запись.")
        _ensure_other_admin(user)
    if user.is_active == active:
        return False
    user.is_active = active
    if not active:
        _revoke_sessions(user.id)
    _save_change("user.unblocked" if active else "user.blocked", user, actor_id)
    return True


def reset_password(user, actor_id, password):
    """Replace the hash and revoke all active sessions in one transaction."""
    user.password_hash = bcrypt.generate_password_hash(password).decode("ascii")
    _revoke_sessions(user.id)
    _save_change("user.password_reset", user, actor_id)


def change_role(user, actor_id, role_name):
    if user.role.name == role_name:
        return False
    _ensure_other_admin(user)
    if role_name == "patient" and not db.session.scalar(select(User.patient.has()).where(User.id == user.id)):
        raise AccountChangeError("Роль пациента можно назначить только учётной записи с профилем пациента.")
    user.role = get_or_create_role(role_name)
    _revoke_sessions(user.id)
    _save_change("user.role_changed", user, actor_id)
    return True
