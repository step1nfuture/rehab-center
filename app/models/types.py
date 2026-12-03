from cryptography.fernet import Fernet
from flask import current_app
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator


class EncryptedString(TypeDecorator):
    """Store authenticated Fernet ciphertext in a TEXT column."""

    impl = Text
    cache_ok = True

    @staticmethod
    def _fernet():
        key = current_app.config.get("FERNET_KEY")
        if not key:
            raise RuntimeError("Укажите FERNET_KEY в .env.")
        return Fernet(key.encode("ascii"))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return self._fernet().encrypt(value.encode("utf-8")).decode("ascii")

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return self._fernet().decrypt(value.encode("ascii")).decode("utf-8")
