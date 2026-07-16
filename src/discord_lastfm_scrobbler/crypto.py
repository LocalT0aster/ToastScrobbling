from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class SessionCipher:
    def __init__(self, key: str) -> None:
        try:
            self._fernet = Fernet(key.encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise ValueError(
                "APP_ENCRYPTION_KEY is not a valid Fernet key. Generate one with the command "
                "shown in .env.example."
            ) from exc

    def encrypt(self, session_key: str) -> bytes:
        return self._fernet.encrypt(session_key.encode("utf-8"))

    def decrypt(self, encrypted_session_key: bytes) -> str:
        try:
            return self._fernet.decrypt(encrypted_session_key).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError(
                "Could not decrypt a stored Last.fm session key. "
                "The encryption key may have changed."
            ) from exc
