from pathlib import Path

import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import bcrypt, db
from app.models import User
from app.services.audit import record_event
from app.services.auth import get_or_create_role
from app.services.credentials import USERNAME_PATTERN, password_complexity_error
from app.services.datalens import export_csv


@click.command("create-staff")
@click.argument("role", type=click.Choice(("admin", "therapist")))
@click.argument("username")
@with_appcontext
def create_staff(role, username):
    """Create an admin or therapist account using a hidden password prompt."""
    _create_staff(role, username)


@click.command("create-admin")
@click.argument("username")
@with_appcontext
def create_admin(username):
    """Create an administrator using a hidden password prompt."""
    _create_staff("admin", username)


@click.command("create-therapist")
@click.argument("username")
@with_appcontext
def create_therapist(username):
    """Create a therapist using a hidden password prompt."""
    _create_staff("therapist", username)


@click.command("export-datalens")
@click.option("--out", type=click.Path(file_okay=False, path_type=Path), default=Path("exports"), show_default=True)
@with_appcontext
def export_datalens(out):
    """Export pseudonymized rehabilitation data as CSV for Yandex DataLens."""
    salt = current_app.config.get("DATALENS_SALT")
    if not salt or not salt.strip():
        raise click.ClickException("Укажите DATALENS_SALT в .env.")
    try:
        export_csv(out, salt)
    except OSError as error:
        raise click.ClickException(f"Не удалось записать CSV в {out}: {error.strerror or error}") from error
    click.echo(f"CSV для DataLens записаны в {out.resolve()}.")


def _create_staff(role, username):
    username = username.strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise click.ClickException("Используйте 3–100 латинских букв, цифр или знаков . _ -.")
    query = select(User.id).where(User.username == username)
    if db.session.scalar(query) is not None:
        raise click.ClickException("Этот логин уже занят.")
    password = click.prompt("Пароль", hide_input=True, confirmation_prompt="Повторите пароль")
    if len(password) < 12 or len(password.encode("utf-8")) > 72:
        raise click.ClickException("Пароль должен содержать не менее 12 символов и занимать до 72 байт UTF-8.")
    error = password_complexity_error(password)
    if error:
        raise click.ClickException(error)

    user = User(username=username, password_hash=bcrypt.generate_password_hash(password).decode("ascii"),
                role=get_or_create_role(role))
    db.session.add(user)
    try:
        db.session.flush()
        record_event("staff.created", target_type="user", target_id=user.id)
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        if db.session.scalar(query) is None:
            raise
        raise click.ClickException("Этот логин уже занят.") from error
    click.echo(f"Создана учётная запись {username}.")
