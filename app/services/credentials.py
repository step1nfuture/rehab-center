import re


USERNAME_PATTERN = re.compile(r"\A[a-z0-9_.-]{3,100}\Z")


def password_complexity_error(password):
    if len(password) < 8:
        return "Введите не менее 8 символов."
    if len(password.encode("utf-8")) > 72:
        return "Пароль должен занимать не более 72 байт в UTF-8."
    if not any(c.isalpha() for c in password) or not any(c.isdecimal() for c in password):
        return "Добавьте хотя бы одну букву и одну цифру."
    return None
