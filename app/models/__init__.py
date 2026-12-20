import sqlalchemy as sa
from flask_login import UserMixin
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.ext.mutable import MutableDict

from app import db

from .types import EncryptedJSON, EncryptedString


class Role(db.Model):
    __tablename__ = "roles"

    id = sa.Column(sa.Integer, primary_key=True)
    name = sa.Column(sa.String(32), nullable=False, unique=True)

    users = db.relationship("User", back_populates="role")


# Учебные имена только для зарезервированных аккаунтов генератора.
DEMO_THERAPISTS = {
    f"rehab-therapist-{i:02d}@seed.local": name
    for i, name in enumerate((
        "Белова Анна Игоревна", "Орлов Михаил Андреевич", "Власова Елена Олеговна",
        "Волков Илья Петрович", "Соколова Мария Ивановна", "Павлов Алексей Сергеевич",
        "Миронова Ирина Викторовна", "Лебедев Иван Романович", "Зайцева Дарья Александровна",
        "Кузнецов Андрей Максимович",
    ), 1)
}


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = sa.Column(sa.Integer, primary_key=True)
    username = sa.Column(sa.String(100), nullable=False, unique=True)
    therapist_name = sa.Column(EncryptedString())
    password_hash = sa.Column(sa.String(255), nullable=False)
    role_id = sa.Column(sa.ForeignKey("roles.id"), nullable=False, index=True)
    is_active = sa.Column(sa.Boolean, nullable=False, server_default=sa.true())

    @property
    def specialist_name(self):
        return self.therapist_name or DEMO_THERAPISTS.get(self.username)

    role = db.relationship("Role", back_populates="users")
    patient = db.relationship("Patient", back_populates="user", uselist=False)
    sessions = db.relationship("Session", back_populates="user")
    login_attempts = db.relationship("LoginAttempt", back_populates="user")
    audit_logs = db.relationship("AuditLog", back_populates="actor")
    authored_plans = db.relationship("RehabPlan", back_populates="rehabilitologist")
    assigned_requests = db.relationship("RehabRequest", back_populates="therapist")


class Session(db.Model):
    __tablename__ = "user_sessions"
    __table_args__ = (
        sa.CheckConstraint("expires_at > created_at", name="expiry_after_creation"),
        sa.CheckConstraint("revoked_at >= created_at", name="revocation_after_creation"),
    )

    id = sa.Column(sa.Integer, primary_key=True)
    user_id = sa.Column(sa.ForeignKey("users.id"), nullable=False, index=True)
    token_hash = sa.Column(sa.String(128), nullable=False, unique=True)
    created_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    expires_at = sa.Column(sa.DateTime(timezone=True), nullable=False, index=True)
    revoked_at = sa.Column(sa.DateTime(timezone=True))

    user = db.relationship("User", back_populates="sessions")


class LoginAttempt(db.Model):
    __tablename__ = "login_attempts"
    __table_args__ = (
        sa.Index("ix_login_attempts_username_attempted_at", "username", "attempted_at"),
        sa.Index("ix_login_attempts_ip_attempted_at", "ip_address", "attempted_at"),
    )

    id = sa.Column(sa.Integer, primary_key=True)
    user_id = sa.Column(sa.ForeignKey("users.id", ondelete="SET NULL"), index=True)
    username = sa.Column(sa.String(100), nullable=False)
    ip_address = sa.Column(sa.String(45))
    attempted_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    succeeded = sa.Column(sa.Boolean, nullable=False)

    user = db.relationship("User", back_populates="login_attempts")


class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    __table_args__ = (sa.Index("ix_audit_logs_target", "target_type", "target_id"),)

    id = sa.Column(sa.Integer, primary_key=True)
    actor_id = sa.Column(sa.ForeignKey("users.id", ondelete="SET NULL"), index=True)
    occurred_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), index=True)
    action = sa.Column(sa.String(80), nullable=False)
    target_type = sa.Column(sa.String(80))
    target_id = sa.Column(sa.Integer)
    succeeded = sa.Column(sa.Boolean, nullable=False)

    actor = db.relationship("User", back_populates="audit_logs")


class Patient(db.Model):
    __tablename__ = "patients"

    id = sa.Column(sa.Integer, primary_key=True)
    user_id = sa.Column(sa.ForeignKey("users.id"), unique=True)
    full_name = sa.Column(sa.String(255), nullable=False, index=True)
    birth_date = sa.Column(sa.Date, nullable=False)
    phone = sa.Column(EncryptedString())
    passport = sa.Column(EncryptedString())
    snils = sa.Column(EncryptedString())
    diagnosis = sa.Column(EncryptedString())

    user = db.relationship("User", back_populates="patient")
    plans = db.relationship("RehabPlan", back_populates="patient")
    bookings = db.relationship("EquipmentBooking", back_populates="patient")
    rehabilitation_requests = db.relationship("RehabRequest", back_populates="patient")


class RehabRequest(db.Model):
    __tablename__ = "rehab_requests"
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('submitted', 'assigned', 'in_progress', 'completed', 'declined', 'cancelled')", name="valid_status"
        ),
        sa.Index("ix_rehab_requests_patient_created", "patient_id", "created_at"),
        sa.Index("ix_rehab_requests_assigned_therapist_created", "assigned_therapist_id", "created_at"),
    )

    id = sa.Column(sa.Integer, primary_key=True)
    patient_id = sa.Column(sa.ForeignKey("patients.id"), nullable=False)
    assigned_therapist_id = sa.Column(sa.ForeignKey("users.id"))
    reason = sa.Column(EncryptedString(), nullable=False)
    status = sa.Column(sa.String(16), nullable=False, server_default="submitted")
    created_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())

    patient = db.relationship("Patient", back_populates="rehabilitation_requests")
    therapist = db.relationship("User", back_populates="assigned_requests")
    plan = db.relationship("RehabPlan", back_populates="rehab_request", uselist=False)


class RehabPlan(db.Model):
    __tablename__ = "rehab_plans"
    __table_args__ = (
        sa.CheckConstraint("end_date >= start_date", name="ordered_dates"),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'completed', 'cancelled')", name="valid_status"
        ),
        sa.Index("ix_rehab_plans_patient_start", "patient_id", "start_date"),
        sa.Index("ix_rehab_plans_rehabilitologist_status", "rehabilitologist_id", "status"),
    )

    id = sa.Column(sa.Integer, primary_key=True)
    request_id = sa.Column(sa.ForeignKey("rehab_requests.id"), unique=True)
    patient_id = sa.Column(sa.ForeignKey("patients.id"), nullable=False)
    rehabilitologist_id = sa.Column(sa.ForeignKey("users.id"), nullable=False)
    start_date = sa.Column(sa.Date, nullable=False)
    end_date = sa.Column(sa.Date)
    goal = sa.Column(EncryptedString(), nullable=False)
    status = sa.Column(sa.String(16), nullable=False, server_default="draft")

    patient = db.relationship("Patient", back_populates="plans")
    rehab_request = db.relationship("RehabRequest", back_populates="plan")
    rehabilitologist = db.relationship("User", back_populates="authored_plans")
    items = db.relationship("PlanItem", back_populates="plan")
    progress_records = db.relationship("ProgressRecord", back_populates="plan")


class PlanItem(db.Model):
    __tablename__ = "plan_items"
    __table_args__ = (
        sa.CheckConstraint("kind IN ('exercise', 'procedure')", name="valid_kind"),
        sa.CheckConstraint("duration_minutes > 0", name="positive_duration"),
        sa.CheckConstraint(
            "status IN ('scheduled', 'completed', 'missed', 'cancelled')", name="valid_status"
        ),
        sa.Index("ix_plan_items_plan_date", "plan_id", "scheduled_date"),
    )

    id = sa.Column(sa.Integer, primary_key=True)
    plan_id = sa.Column(sa.ForeignKey("rehab_plans.id"), nullable=False)
    equipment_id = sa.Column(sa.ForeignKey("equipment.id"), index=True)
    kind = sa.Column(sa.String(16), nullable=False)
    title = sa.Column(EncryptedString(), nullable=False)
    scheduled_date = sa.Column(sa.Date, nullable=False)
    duration_minutes = sa.Column(sa.Integer, nullable=False)
    status = sa.Column(sa.String(16), nullable=False, server_default="scheduled")

    plan = db.relationship("RehabPlan", back_populates="items")
    equipment = db.relationship("Equipment", back_populates="plan_items")


class Equipment(db.Model):
    __tablename__ = "equipment"
    __table_args__ = (
        sa.CheckConstraint(
            "condition IN ('available', 'maintenance', 'out_of_service')", name="valid_condition"
        ),
        sa.Index("ix_equipment_type_condition", "equipment_type", "condition"),
    )

    id = sa.Column(sa.Integer, primary_key=True)
    name = sa.Column(sa.String(255), nullable=False)
    equipment_type = sa.Column(sa.String(100), nullable=False)
    inventory_number = sa.Column(sa.String(64), nullable=False, unique=True)
    condition = sa.Column(sa.String(16), nullable=False, server_default="available")
    maintenance_date = sa.Column(sa.Date)

    plan_items = db.relationship("PlanItem", back_populates="equipment")
    bookings = db.relationship("EquipmentBooking", back_populates="equipment")


class EquipmentBooking(db.Model):
    __tablename__ = "equipment_bookings"

    id = sa.Column(sa.Integer, primary_key=True)
    equipment_id = sa.Column(sa.ForeignKey("equipment.id"), nullable=False)
    patient_id = sa.Column(sa.ForeignKey("patients.id"), nullable=False)
    booked_by_id = sa.Column(sa.ForeignKey("users.id"))
    plan_item_id = sa.Column(sa.ForeignKey("plan_items.id", ondelete="SET NULL"), unique=True)
    starts_at = sa.Column(sa.DateTime(timezone=True), nullable=False)
    ends_at = sa.Column(sa.DateTime(timezone=True), nullable=False)

    __table_args__ = (
        sa.CheckConstraint("ends_at > starts_at", name="positive_interval"),
        sa.Index("ix_equipment_bookings_equipment_start", "equipment_id", "starts_at"),
        sa.Index("ix_equipment_bookings_patient_start", "patient_id", "starts_at"),
        sa.Index("ix_equipment_bookings_booker_start", "booked_by_id", "starts_at"),
        ExcludeConstraint(
            (equipment_id, "="),
            (sa.func.tstzrange(starts_at, ends_at, "[)"), "&&"),
            using="gist",
            name="ex_equipment_bookings_overlap",
        ).ddl_if(dialect="postgresql"),
        ExcludeConstraint((patient_id, "="), (sa.func.tstzrange(starts_at, ends_at, "[)"), "&&"),
                          where=sa.text("plan_item_id IS NOT NULL"), using="gist",
                          name="ex_equipment_bookings_patient_overlap").ddl_if(dialect="postgresql"),
    )

    equipment = db.relationship("Equipment", back_populates="bookings")
    patient = db.relationship("Patient", back_populates="bookings")
    booked_by = db.relationship("User")


class ProgressRecord(db.Model):
    __tablename__ = "progress_records"
    __table_args__ = (sa.Index("ix_progress_records_plan_recorded", "plan_id", "recorded_at"),)

    id = sa.Column(sa.Integer, primary_key=True)
    plan_id = sa.Column(sa.ForeignKey("rehab_plans.id"), nullable=False)
    recorded_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    metrics = sa.Column(MutableDict.as_mutable(EncryptedJSON()), nullable=False)
    comment = sa.Column(EncryptedString())

    plan = db.relationship("RehabPlan", back_populates="progress_records")
