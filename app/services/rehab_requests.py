from sqlalchemy import select

from app.models import RehabRequest, Role, User


REQUEST_STATUS_LABELS = {
    "submitted": "Подана",
    "assigned": "Назначен реабилитолог",
    "in_progress": "В работе",
    "completed": "Завершена",
    "declined": "Отклонена",
    "cancelled": "Отменена",
}


def request_list():
    return select(RehabRequest).order_by(RehabRequest.created_at.desc(), RehabRequest.id.desc())


def requests_for_therapist(therapist_id):
    return request_list().where(RehabRequest.assigned_therapist_id == therapist_id)


def active_therapists():
    return select(User).join(User.role).where(Role.name == "therapist", User.is_active.is_(True))
