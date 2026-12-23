import re
from datetime import date, timedelta

from flask import Blueprint, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf import FlaskForm
from sqlalchemy import select
from wtforms import DateField, PasswordField, StringField
from wtforms.validators import DataRequired, EqualTo, Length, Optional, Regexp, ValidationError

from app import db
from app.models import Patient
from app.services.audit import record_event
from app.services.auth import SESSION_TOKEN, authenticate, register_patient, revoke_session
from app.services.credentials import USERNAME_PATTERN, password_complexity_error

bp = Blueprint("auth", __name__, url_prefix="/auth")

LOGIN_PATTERN = re.compile(r"\A[a-z0-9_.-]{3,100}(?:@seed\.local)?\Z")
USERNAME_FORMAT_MESSAGE = "Используйте 3–100 латинских букв, цифр или знаков . _ -."
MAX_PATIENT_AGE = 150


def _earliest_birth_date(today):
    year = today.year - MAX_PATIENT_AGE - 1
    try:
        cutoff = today.replace(year=year)
    except ValueError:  # February 29 in a non-leap cutoff year.
        cutoff = date(year, 2, 28)
    return cutoff + timedelta(days=1)


def _clean(value):
    return value.strip() if value is not None else None


def _username(value):
    return value.strip().lower() if value is not None else None


def _bcrypt_length(form, field):
    if len(field.data.encode("utf-8")) > 72:
        raise ValidationError("Пароль должен занимать не более 72 байт в UTF-8.")


def _password_complexity(form, field):
    error = password_complexity_error(field.data)
    if error:
        raise ValidationError(error)


class LoginForm(FlaskForm):
    username = StringField("Логин", filters=[_username], validators=[
        DataRequired(message="Введите логин."),
        Length(max=100, message="Логин должен содержать не более 100 символов."),
        Regexp(LOGIN_PATTERN, message=f"{USERNAME_FORMAT_MESSAGE} Демо-логин заканчивается на @seed.local."),
    ])
    password = PasswordField("Пароль", validators=[
        DataRequired(message="Введите пароль."), _bcrypt_length,
    ])


def _phone(value):
    if not value or not value.strip():
        return ""
    digits = re.sub(r"[ ()\u00a0\u202f-]", "", value.strip())
    if re.fullmatch(r"(?:\+7|7|8)?[3489][0-9]{9}", digits):
        return "+7" + digits[-10:]
    return value.strip()


class RegistrationForm(LoginForm):
    username = StringField("Логин", filters=[_username], validators=[
        DataRequired(message="Введите логин."),
        Regexp(USERNAME_PATTERN, message=USERNAME_FORMAT_MESSAGE),
    ])
    full_name = StringField("ФИО", filters=[_clean], validators=[
        DataRequired(message="Введите ФИО."),
        Length(max=255, message="Максимум 255 символов."),
        Regexp(r"\A[^\W\d_]+(?:[ '’\-][^\W\d_]+)+\Z", message="Введите имя и фамилию буквами; допускаются пробел, дефис и апостроф."),
    ])
    phone = StringField("Телефон (необязательно)", filters=[_phone], validators=[
        Optional(), Regexp(r"\A\+7[3489][0-9]{9}\Z", message="Введите 10 цифр без кода страны или номер с +7, 7 или 8."),
    ], render_kw={"type": "tel", "inputmode": "tel", "placeholder": "+7 (999) 123-45-67",
                  "aria-describedby": "phone-hint", "data-phone": "true"})
    birth_date = DateField("Дата рождения", validators=[DataRequired(message="Введите дату рождения.")])
    password = PasswordField("Пароль", validators=[
        DataRequired(message="Введите пароль."),
        _password_complexity,
    ])
    password_repeat = PasswordField("Повторите пароль", validators=[
        DataRequired(message="Повторите пароль."),
        EqualTo("password", message="Пароли должны совпадать."),
    ])

    def __init__(self):
        super().__init__()
        self.today = date.today()
        self.birth_min = _earliest_birth_date(self.today)
        self.birth_date.render_kw = {"min": self.birth_min.isoformat(), "max": self.today.isoformat()}

    def validate_birth_date(self, field):
        if field.data > self.today:
            raise ValidationError("Дата рождения не может быть в будущем.")
        if field.data < self.birth_min:
            raise ValidationError(f"Возраст не должен превышать {MAX_PATIENT_AGE} лет.")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("auth.account"))
    form = RegistrationForm()
    if form.validate_on_submit():
        if register_patient(form.username.data, form.password.data, form.full_name.data, form.birth_date.data, phone=form.phone.data or None):
            return redirect(url_for("auth.login", registered=1))
        form.username.errors.append("Этот логин уже занят.")
    return render_template("auth/register.html", form=form)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("auth.account"))
    form = LoginForm()
    error = None
    status = 200
    if form.validate_on_submit():
        user, token, limited = authenticate(form.username.data, form.password.data, request.remote_addr)
        if user is not None:
            session.clear()
            login_user(user)
            session[SESSION_TOKEN] = token
            return redirect(url_for("auth.account"))
        if limited:
            error = "Слишком много попыток входа. Повторите позже."
            status = 429
        else:
            error = "Неверный логин или пароль."
    elif request.method == "POST":
        record_event("auth.login", target_type="user", succeeded=False)
        db.session.commit()
    return render_template("auth/login.html", form=form, error=error), status


@bp.get("/account")
@login_required
def account():
    patient_name = None
    if current_user.role.name == "patient":
        patient_name = db.session.scalar(select(Patient.full_name).where(Patient.user_id == current_user.id))
    return render_template("auth/account.html", patient_name=patient_name)


@bp.post("/logout")
@login_required
def logout():
    revoke_session(current_user.id)
    logout_user()
    session.clear()
    return redirect(url_for("index"))
