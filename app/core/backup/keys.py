"""The keys of the encrypted local backups.

A key is 32 random bytes of its own: it is derived from nothing, so a backup opens on any
computer that has the file and the key. The server needs the key every night, so it keeps
it in ``<data>/.backup-keys.json``, next to ``.secret_key``: never in a backup (a backup
holds the database and ``uploads/`` only), never in the database, a log, the change log or
an address. The super-administrator keeps the same key outside the server as the
*recovery key*: 56 letters and digits in groups of four, the last characters of which are a
checksum, so a slip of the pen is told from a wrong key.

A new key starts as *pending* and encrypts nothing until the person proves that it was
saved (``confirm``). A replaced key stays in the file: older backups open with it. Keys are
named by their *number*, the beginning of the SHA-256 the encrypted file carries in its
header; it says nothing about the key itself.

The database remembers only that encryption is on and the number of the key
(``Club.settings`` of the installation's first club). It goes into the backups, so a
restore on another computer finds out that the key is not there and says so instead of
silently going back to plain backups.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core import sealed
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import Club

log = logging.getLogger("scm.backup.keys")

KEYS_NAME = ".backup-keys.json"
SETTINGS_KEY = "backup_encryption"  # in Club.settings
GROUP = 4
# Seconds between the attempts of a backup to read a file that is held for a moment.
READ_AGAIN_AFTER = (0.3, 1.0)
_CHECK_LEN = 3  # 32 + 3 bytes are exactly 56 characters of base32
_TEXT_LEN = 56
# What a hand-written key is usually misread as: digits that are not in the alphabet, and
# the Cyrillic letters that look like the Latin ones (typed with the wrong keyboard).
_LOOKALIKES = str.maketrans(
    "018\u0410\u0412\u0415\u0406\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425",
    "OIBABEIKMHOPCTYX",
)

# The states of the page.
OFF, PENDING, ON, MISSING = "off", "pending", "on", "missing"


class KeyMistyped(Exception):
    """The text is not a recovery key: a character is wrong, missing or superfluous."""


@dataclass(frozen=True)
class BackupKey:
    secret: bytes = field(repr=False)
    created_at: datetime | None = None

    @property
    def id(self) -> str:
        return sealed.key_id(self.secret).hex()

    @property
    def number(self) -> str:
        return key_number(self.id)


@dataclass(frozen=True)
class KeyRing:
    keys: dict[str, BackupKey] = field(default_factory=dict)
    active_id: str | None = None
    pending_id: str | None = None

    @property
    def active(self) -> BackupKey | None:
        return self.keys.get(self.active_id or "")

    @property
    def pending(self) -> BackupKey | None:
        return self.keys.get(self.pending_id or "")


# ---- the recovery key as text -------------------------------------------------------------


def key_number(key_id: str) -> str:
    """The number people compare: ``3F2A-91BC``."""
    return f"{key_id[:4]}-{key_id[4:8]}".upper()


def _check(secret: bytes) -> bytes:
    return hashlib.sha256(b"scm-backup-recovery-key" + secret).digest()[:_CHECK_LEN]


def recovery_text(key: BackupKey) -> str:
    text = base64.b32encode(key.secret + _check(key.secret)).decode()
    return "-".join(text[i : i + GROUP] for i in range(0, len(text), GROUP))


def _normal(text: str) -> str:
    return "".join(c for c in text.upper() if c.isalnum()).translate(_LOOKALIKES)


def parse_recovery(text: str) -> BackupKey:
    """The key out of what a person typed: any case, spaces or dashes. ``KeyMistyped``
    when it cannot be a recovery key."""
    normal = _normal(text)
    if len(normal) != _TEXT_LEN:
        raise KeyMistyped
    try:
        raw = base64.b32decode(normal)
    except (binascii.Error, ValueError) as e:
        raise KeyMistyped from e
    secret, check = raw[: sealed.KEY_LEN], raw[sealed.KEY_LEN :]
    if check != _check(secret):
        raise KeyMistyped
    return BackupKey(secret)


# ---- the file -----------------------------------------------------------------------------

_lock = threading.Lock()


def _path(settings: Settings) -> Path:
    return settings.data_dir / KEYS_NAME


def _moment(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _parse(raw: str) -> KeyRing:
    data = json.loads(raw)
    keys: dict[str, BackupKey] = {}
    for item in data["keys"]:
        key = BackupKey(base64.b64decode(item["key"]), _moment(item.get("created_at")))
        if len(key.secret) != sealed.KEY_LEN:
            raise ValueError("key length")
        keys[key.id] = key
    return KeyRing(keys, data.get("active"), data.get("pending"))


def _read(settings: Settings) -> KeyRing | None:
    """The file as it is; None when its content is damaged."""
    try:
        return _parse(_path(settings).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return KeyRing()
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        log.error("The file of the backup keys is damaged: %s", type(e).__name__)
        return None


def load(settings: Settings) -> KeyRing:
    """The keys this server has. A file that cannot be read counts as no keys: the page
    and «Потребує уваги» then say that the key is not on the server."""
    try:
        return _read(settings) or KeyRing()
    except OSError as e:
        log.error("Backup keys cannot be read: %s", type(e).__name__)
        return KeyRing()


def active_for_backup(settings: Settings) -> BackupKey | None:
    """The key a new backup is encrypted with; None when encryption is off. Unlike
    ``load`` it raises ``OSError`` when the file is there and still cannot be read after
    a moment (held by another program): a backup must not turn plain because of that."""
    for wait in READ_AGAIN_AFTER:
        try:
            return (_read(settings) or KeyRing()).active
        except OSError:
            time.sleep(wait)
    return (_read(settings) or KeyRing()).active


def _save(settings: Settings, ring: KeyRing) -> None:
    path = _path(settings)
    part = path.with_name(path.name + ".part")
    data = {
        "version": 1,
        "active": ring.active_id,
        "pending": ring.pending_id,
        "keys": [
            {
                "key": base64.b64encode(k.secret).decode(),
                "created_at": k.created_at.isoformat() if k.created_at else None,
            }
            for k in ring.keys.values()
        ],
    }
    with contextlib.suppress(FileNotFoundError):
        part.unlink()
    fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(part, path)


@contextlib.contextmanager
def _changing(settings: Settings) -> Iterator[KeyRing]:
    """The present keys, read again under the lock. A damaged file is put aside, never
    written over: a key that can still be read out of it by hand is not lost."""
    with _lock:
        ring = _read(settings)
        if ring is None:
            path = _path(settings)
            os.replace(path, path.with_name(f"{path.name}.damaged-{utcnow():%Y%m%d-%H%M%S}"))
        yield ring or KeyRing()


# ---- what is done with them ---------------------------------------------------------------


def start(settings: Settings) -> BackupKey:
    """The pending key: the one already waiting to be confirmed, else a new one."""
    with _changing(settings) as ring:
        if ring.pending is not None:
            return ring.pending
        key = BackupKey(secrets.token_bytes(sealed.KEY_LEN), utcnow())
        _save(settings, replace(ring, keys={**ring.keys, key.id: key}, pending_id=key.id))
        return key


def cancel(settings: Settings) -> None:
    """Forget the pending key; nothing was encrypted with it."""
    with _changing(settings) as ring:
        if ring.pending_id is None:
            return
        keys = {i: k for i, k in ring.keys.items() if i != ring.pending_id}
        _save(settings, replace(ring, keys=keys, pending_id=None))


def typed_back(key: BackupKey, answer: str) -> bool:
    """Whether ``answer`` is the saved key or its last group: the proof that it was saved."""
    whole, typed = _normal(recovery_text(key)), _normal(answer)
    return secrets.compare_digest(typed.encode(), whole.encode()) or secrets.compare_digest(
        typed.encode(), whole[-GROUP:].encode()
    )


def confirm(settings: Settings, answer: str) -> BackupKey | None:
    """The person typed the saved key, or its last group, back: from now on backups are
    encrypted with it. None when the answer does not fit or no key is waiting."""
    with _changing(settings) as ring:
        key = ring.pending
        if key is None or not typed_back(key, answer):
            return None
        _save(settings, replace(ring, active_id=key.id, pending_id=None))
        return key


def turn_off(settings: Settings) -> None:
    """New backups are plain again. The keys stay: the encrypted ones open with them."""
    with _changing(settings) as ring:
        if ring.active_id is not None:
            _save(settings, replace(ring, active_id=None))


def add(settings: Settings, key: BackupKey, *, activate: bool = False) -> None:
    """Keep a key the person typed (after a restore on another computer)."""
    with _changing(settings) as ring:
        known = ring.keys.get(key.id) or replace(key, created_at=key.created_at or utcnow())
        ring = replace(ring, keys={**ring.keys, key.id: known})
        if activate:
            pending = None if ring.pending_id == key.id else ring.pending_id
            ring = replace(ring, active_id=key.id, pending_id=pending)
        _save(settings, ring)


def resume(settings: Settings, key_id: str) -> BackupKey | None:
    """Encrypt again with a key this server still has (a restored database says that
    encryption is on, and here it was turned off). None when the key is not here."""
    with _changing(settings) as ring:
        key = ring.keys.get(key_id)
        if key is None or key_id == ring.pending_id:
            return None
        _save(settings, replace(ring, active_id=key_id))
        return key


# ---- what the database remembers ----------------------------------------------------------


def expected_id(club: Club | None) -> str | None:
    """The id of the key encryption is on with, by the installation's first club."""
    data = (club.settings or {}).get(SETTINGS_KEY) if club is not None else None
    value = data.get("key_id") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else None


def remember(session: Session, key: BackupKey | None) -> None:
    """Note in the database that encryption is on with ``key`` (None: off)."""
    from app.core.backup.mirror import primary_club

    club = primary_club(session)
    if club is None:
        return
    settings = dict(club.settings or {})  # a new dict: the column is not tracked in place
    if key is None:
        settings.pop(SETTINGS_KEY, None)
    else:
        settings[SETTINGS_KEY] = {"key_id": key.id}
    club.settings = settings


def state(ring: KeyRing, club: Club | None) -> str:
    """``on``; ``missing`` (the database says it is on, and this server has no key in use:
    backups are plain; the key itself may still be in the ring, see ``resume``);
    ``pending``; ``off``. A new key waiting while an old one works is still ``on``."""
    if ring.active is not None:
        return ON
    if expected_id(club) is not None:
        return MISSING
    return PENDING if ring.pending is not None else OFF
