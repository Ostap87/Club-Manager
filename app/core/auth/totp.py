"""TOTP primitives for 2FA: secret encryption, code checks, recovery codes, local QR.

* The TOTP secret is stored encrypted with Fernet (AES-128-CBC + HMAC-SHA256). The key is
  derived with HKDF-SHA256 from ``settings.resolved_secret_key()``, so a database copy alone
  does not reveal secrets. Changing the app secret key makes stored secrets unreadable:
  users then need a 2FA reset (``python -m app.cli reset-2fa``).
* Codes are RFC 6238 (SHA-1, 6 digits, 30 s), accepted for the current step +/- 1. The
  caller stores the accepted step and rejects any step that is not later (no replay).
* Recovery codes are random, shown once, stored only as Argon2 hashes.
* The QR code is generated locally as inline SVG (no network).
"""

from __future__ import annotations

import base64
import hmac
import secrets
import time

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.auth.passwords import hash_password, verify_password

PERIOD = 30
DIGITS = 6
VALID_WINDOW = 1
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes (0/o, 1/l/i)
_PREFIX = "f1:"


class SecretUnreadable(Exception):
    """The stored secret cannot be decrypted (for example, the app secret key changed)."""


def _fernet(app_secret: str) -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"scm-totp-secret-v1").derive(
        app_secret.encode()
    )
    return Fernet(base64.urlsafe_b64encode(key))


def new_secret() -> str:
    return pyotp.random_base32()  # 32 base32 chars = 160 bits


def encrypt_secret(secret: str, app_secret: str) -> str:
    return _PREFIX + _fernet(app_secret).encrypt(secret.encode()).decode()


def decrypt_secret(stored: str, app_secret: str, *, max_age: int | None = None) -> str:
    """``max_age``: seconds since it was encrypted (the token carries its time); an older
    one counts as unreadable."""
    if not stored.startswith(_PREFIX):
        raise SecretUnreadable()
    try:
        return _fernet(app_secret).decrypt(stored[len(_PREFIX) :].encode(), ttl=max_age).decode()
    except InvalidToken as e:
        raise SecretUnreadable() from e


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD)


def code_at(secret: str, step: int) -> str:
    return pyotp.TOTP(secret, digits=DIGITS, interval=PERIOD).at(step * PERIOD)


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code if not ch.isspace() and ch != "-").lower()


def matching_step(
    secret: str, code: str, *, last_step: int | None, now: float | None = None
) -> int | None:
    """Return the time step the code belongs to, or None. Steps not later than
    ``last_step`` are refused, so one code cannot be used twice."""
    code = normalize_code(code)
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = current_step(now)
    for candidate in range(step - VALID_WINDOW, step + VALID_WINDOW + 1):
        if last_step is not None and candidate <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, candidate), code):
            return candidate
    return None


def clock_difference(secret: str, code: str, *, now: float | None = None) -> int | None:
    """Minutes the phone is ahead of this computer (negative: behind) when a code that was
    refused is right for another moment: within an hour, or about whole hours away (a
    clock set by hand to another time zone). Only to say why; such a code never counts."""
    code = normalize_code(code)
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = current_step(now)
    hour = 3600 // PERIOD
    offsets = set(range(-hour, hour + 1))
    for hours in range(2, 15):
        for near in range(-2, 3):
            offsets |= {hours * hour + near, -hours * hour + near}
    for offset in sorted(offsets, key=abs):
        if abs(offset) > VALID_WINDOW and hmac.compare_digest(code_at(secret, step + offset), code):
            minutes = max(1, round(abs(offset) * PERIOD / 60))
            return minutes if offset > 0 else -minutes
    return None


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    return pyotp.TOTP(secret, digits=DIGITS, interval=PERIOD).provisioning_uri(
        name=account, issuer_name=issuer
    )


def qr_svg(uri: str) -> str:
    """Inline SVG of the otpauth URI, black on white (scanners need contrast in dark UI too)."""
    qr = segno.make(uri, error="m")
    return str(qr.svg_inline(scale=5, border=2, dark="#000", light="#fff"))


def manual_key(secret: str) -> str:
    """The secret in groups of four for typing into an authenticator app."""
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


def new_recovery_codes() -> list[str]:
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def hash_recovery_code(code: str) -> str:
    return hash_password(normalize_code(code))


def looks_like_recovery_code(code: str) -> bool:
    """Only such a text is worth comparing with the stored hashes, which takes long."""
    normalized = normalize_code(code)
    return len(normalized) == 10 and set(normalized) <= set(_RECOVERY_ALPHABET)


def recovery_code_matches(code_hash: str, code: str) -> bool:
    return looks_like_recovery_code(code) and verify_password(code_hash, normalize_code(code))
