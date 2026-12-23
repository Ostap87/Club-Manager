"""Encryption of cloud copies and of stored OAuth tokens.

**Files** (``SCMC1`` format): AES-256-GCM in chunks of 4 MiB, the format of
``app.core.sealed`` with the mark ``SCMC1``.

The 32-byte key is ``SCM_CLOUD_ENCRYPTION_KEY`` when set (exported earlier with
``python -m app.modules.cloud key-export``), otherwise derived with HKDF-SHA256 from the
app secret key. **Losing that key makes encrypted cloud copies unreadable**: keep the
exported key in a password manager. The key id (first 8 bytes of SHA-256 of the key) lets
a restore say "wrong key" instead of "corrupted".

**Tokens** are encrypted like 2FA secrets: Fernet with a key derived (HKDF) from the app
secret key (``app.core.auth.totp`` approach, separate ``info``).
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import BinaryIO

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core import sealed
from app.core.sealed import CHUNK, HEADER_LEN, Corrupted, CryptoError, WrongKey, key_id

__all__ = [
    "CHUNK",
    "HEADER_LEN",
    "MAGIC",
    "Corrupted",
    "CryptoError",
    "WrongKey",
    "decrypt_bytes",
    "decrypt_file",
    "encrypt_bytes",
    "encrypt_file",
    "export_key",
    "file_key",
    "is_encrypted",
    "key_id",
    "open_token",
    "seal_token",
]

MAGIC = b"SCMC1"
TOKEN_PREFIX = "c1:"  # noqa: S105 - a format marker, not a secret


def _hkdf(secret: str, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(secret.encode())


def file_key(app_secret: str, configured: str = "") -> bytes:
    """The 32-byte file key: the configured (exported) key, or derived from the app secret."""
    if configured:
        try:
            raw = base64.urlsafe_b64decode(configured.strip() + "==")
        except ValueError as e:
            raise CryptoError("SCM_CLOUD_ENCRYPTION_KEY is not valid base64") from e
        if len(raw) != 32:
            raise CryptoError("SCM_CLOUD_ENCRYPTION_KEY must encode 32 bytes")
        return raw
    return _hkdf(app_secret, b"scm-cloud-files-v1")


def export_key(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode().rstrip("=")


def is_encrypted(head: bytes) -> bool:
    return head.startswith(MAGIC)


def encrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes) -> None:
    sealed.encrypt_stream(src, dst, key, MAGIC)


def decrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes) -> None:
    sealed.decrypt_stream(src, dst, key, MAGIC)


def encrypt_bytes(data: bytes, key: bytes) -> bytes:
    import io

    out = io.BytesIO()
    encrypt_stream(io.BytesIO(data), out, key)
    return out.getvalue()


def decrypt_bytes(data: bytes, key: bytes) -> bytes:
    import io

    out = io.BytesIO()
    decrypt_stream(io.BytesIO(data), out, key)
    return out.getvalue()


def encrypt_file(src: Path, dst: Path, key: bytes) -> None:
    with src.open("rb") as fin, dst.open("wb") as fout:
        encrypt_stream(fin, fout, key)


def decrypt_file(src: Path, dst: Path, key: bytes) -> None:
    with src.open("rb") as fin, dst.open("wb") as fout:
        decrypt_stream(fin, fout, key)


# ---- tokens ---------------------------------------------------------------------------


def _token_fernet(app_secret: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_hkdf(app_secret, b"scm-cloud-token-v1")))


def seal_token(value: str, app_secret: str) -> str:
    return TOKEN_PREFIX + _token_fernet(app_secret).encrypt(value.encode()).decode()


def open_token(stored: str, app_secret: str) -> str:
    if not stored.startswith(TOKEN_PREFIX):
        raise WrongKey("unknown token format")
    try:
        return _token_fernet(app_secret).decrypt(stored[len(TOKEN_PREFIX) :].encode()).decode()
    except InvalidToken as e:
        raise WrongKey("the token was sealed with another app secret key") from e
