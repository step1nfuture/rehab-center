from sqlalchemy import select

from app.models import RehabRequest, Role, User


REQUEST_STATUS_LABELS = {
    "submitted": "Подана",
    "assigned": "Назначен реабилитолог",
    "completed": "Завершена",
    "declined": "Отклонена",
}


def request_list():
    return select(RehabRequest).order_by(RehabRequest.created_at.desc(), RehabRequest.id.desc())


def active_therapists():
    return select(User).join(User.role).where(Role.name == "therapist", User.is_active.is_(True))
