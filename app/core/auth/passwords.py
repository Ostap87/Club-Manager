"""Password hashing (Argon2id) and password policy."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()

# Computed once so failed lookups of unknown users take as long as real verifications.
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def password_policy_errors(password: str, *, min_length: int, username: str = "") -> list[str]:
    """Return i18n keys of violated rules (empty list = OK)."""
    errors: list[str] = []
    if len(password) < min_length:
        errors.append("auth.password.too_short")
    if username and username.lower() in password.lower():
        errors.append("auth.password.contains_username")
    if password.strip() != password:
        errors.append("auth.password.whitespace")
    if len(set(password)) < 5:
        errors.append("auth.password.too_simple")
    return errors
