"""Password hashing (Argon2id) and password policy."""

from __future__ import annotations

import base64
import secrets
import unicodedata
from collections.abc import Iterable

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.auth.weak_passwords import is_weak

_hasher = PasswordHasher()

# Computed once so failed lookups of unknown users take as long as real verifications.
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def unknown_password_hash() -> str:
    """A hash no password fits, for an account whose old password must stop working. Random
    instead of computed, so it is ready at once, also while the account is held; comparing
    with it takes as long as with any other."""

    def text(length: int) -> str:
        return base64.b64encode(secrets.token_bytes(length)).decode().rstrip("=")

    h = _hasher
    cost = f"m={h.memory_cost},t={h.time_cost},p={h.parallelism}"
    return f"$argon2id$v=19${cost}${text(h.salt_len)}${text(h.hash_len)}"


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def password_policy_errors(
    password: str, *, min_length: int, username: str = "", names: Iterable[str] = ()
) -> list[str]:
    """Return i18n keys of violated rules (empty list = OK). ``names``: of the club and the
    person (``weak_passwords.guessable_names``), not to be a password by themselves."""
    errors: list[str] = []
    if len(password) < min_length:
        errors.append("auth.password.too_short")
    if username and username.lower() in password.lower():
        errors.append("auth.password.contains_username")
    if password.strip() != password:
        errors.append("auth.password.whitespace")
    if len(set(password)) < 5:
        errors.append("auth.password.too_simple")
    # The same three classes as the live checklist in static/js/app.js (\p{Lu}, \p{Ll}, \p{Nd}).
    categories = {unicodedata.category(c) for c in password}
    if "Lu" not in categories:
        errors.append("auth.password.no_upper")
    if "Ll" not in categories:
        errors.append("auth.password.no_lower")
    if "Nd" not in categories:
        errors.append("auth.password.no_digit")
    if is_weak(password, names):
        errors.append("auth.password.common")
    return errors


# No look-alikes (0/O, 1/l/I): generated passwords are read aloud or retyped.
_GEN_LOWER = "abcdefghijkmnpqrstuvwxyz"
_GEN_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_GEN_DIGITS = "23456789"


def generate_password(length: int = 16) -> str:
    """A random password that satisfies :func:`password_policy_errors`."""
    if length < 12:
        raise ValueError("length must be at least 12")
    alphabet = _GEN_LOWER + _GEN_UPPER + _GEN_DIGITS
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if not password_policy_errors(password, min_length=length):
            return password
