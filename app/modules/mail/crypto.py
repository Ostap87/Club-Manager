"""Mailbox passwords (app passwords) at rest: Fernet with a key derived by HKDF from the
app secret key, the same approach as 2FA secrets (:mod:`app.core.auth.totp`). After a
restore without the original secret key the password cannot be read: the mailbox then
asks for it again (status ``password``)."""

from __future__ import annotations

import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PREFIX = "m1:"


class PasswordUnreadable(Exception):
    """The stored password cannot be decrypted (the app secret key changed)."""


def _fernet(app_secret: str) -> Fernet:
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"scm-mail-password-v1"
    ).derive(app_secret.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def seal(password: str, app_secret: str) -> str:
    return PREFIX + _fernet(app_secret).encrypt(password.encode()).decode()


def unseal(stored: str | None, app_secret: str) -> str:
    if not stored or not stored.startswith(PREFIX):
        raise PasswordUnreadable()
    try:
        return _fernet(app_secret).decrypt(stored[len(PREFIX) :].encode()).decode()
    except InvalidToken as e:
        raise PasswordUnreadable() from e
