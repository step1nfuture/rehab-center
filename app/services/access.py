from functools import wraps

from flask import abort
from flask_login import current_user, login_required


def role_required(*roles):
    def decorate(view):
        @wraps(view)
        @login_required
        def guarded(*args, **kwargs):
            if current_user.role.name not in roles:
                abort(403)
            return view(*args, **kwargs)

        return guarded

    return decorate
