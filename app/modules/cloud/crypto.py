"""Encryption of cloud copies and of stored OAuth tokens.

**Files** (``SCMC1`` format): AES-256-GCM in chunks of 4 MiB, so large backups are
encrypted without holding them in memory twice::

    b"SCMC1" | key id (8 bytes) | nonce prefix (8 bytes) | chunk*
    chunk = length (4 bytes, big endian) | AES-GCM(ciphertext + 16-byte tag)

Each chunk's nonce is the prefix plus the chunk index; the additional data binds the
header, the index and a "last chunk" flag, so chunks cannot be reordered, dropped or
truncated without detection.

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
import hashlib
import os
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"SCMC1"
CHUNK = 4 * 1024 * 1024
HEADER_LEN = len(MAGIC) + 8 + 8
TOKEN_PREFIX = "c1:"  # noqa: S105 - a format marker, not a secret


class CryptoError(Exception):
    """Base class; messages are safe to show."""


class WrongKey(CryptoError):
    pass


class Corrupted(CryptoError):
    pass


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


def key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:8]


def is_encrypted(head: bytes) -> bool:
    return head.startswith(MAGIC)


def _aad(header: bytes, index: int, last: bool) -> bytes:
    return header + struct.pack(">IB", index, 1 if last else 0)


def _nonce(prefix: bytes, index: int) -> bytes:
    return prefix + struct.pack(">I", index)


def _chunks(src: BinaryIO) -> Iterator[tuple[bytes, bool]]:
    current = src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        yield current, not nxt
        if not nxt:
            return
        current = nxt


def encrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes) -> None:
    aes = AESGCM(key)
    prefix = os.urandom(8)
    header = MAGIC + key_id(key) + prefix
    dst.write(header)
    for index, (block, last) in enumerate(_chunks(src)):
        sealed = aes.encrypt(_nonce(prefix, index), block, _aad(header, index, last))
        dst.write(struct.pack(">I", len(sealed)))
        dst.write(sealed)


def decrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes) -> None:
    header = src.read(HEADER_LEN)
    if len(header) != HEADER_LEN or not header.startswith(MAGIC):
        raise Corrupted("not an encrypted cloud copy")
    if header[len(MAGIC) : len(MAGIC) + 8] != key_id(key):
        raise WrongKey("the cloud copy was encrypted with another key")
    prefix = header[len(MAGIC) + 8 :]
    aes = AESGCM(key)
    index = 0
    raw_len = src.read(4)
    if len(raw_len) != 4:
        raise Corrupted("truncated")
    while True:
        (length,) = struct.unpack(">I", raw_len)
        if length > CHUNK + 16:
            raise Corrupted("bad chunk length")
        sealed = src.read(length)
        if len(sealed) != length:
            raise Corrupted("truncated")
        raw_len = src.read(4)
        last = not raw_len
        try:
            dst.write(aes.decrypt(_nonce(prefix, index), sealed, _aad(header, index, last)))
        except InvalidTag as e:
            raise Corrupted("authentication failed") from e
        if last:
            return
        if len(raw_len) != 4:
            raise Corrupted("truncated")
        index += 1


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
