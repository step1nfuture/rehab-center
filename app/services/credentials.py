import re


USERNAME_PATTERN = re.compile(r"\A[a-z0-9_.-]{3,100}\Z")


def password_complexity_error(password):
    if not all(any(check(char) for char in password) for check in (
        str.islower, str.isupper, str.isdigit, lambda char: not char.isalnum() and not char.isspace(),
    )):
        return "Добавьте строчную и прописную буквы, цифру и специальный символ."
    return None
