"""The photo archive of a catalogue import between the preview and "apply".

The page sends back only a token; the archive itself waits in ``<data>/.shop-import/``
(outside the uploads: not in backups, not copied to the cloud). There is at most one
archive per user and club: a new upload replaces it, "cancel", an applied import and a
refused file remove it. Whatever is left is removed two hours after it was uploaded: by
the scheduled job, whenever the import page is opened, and it is never handed out later
than that.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import BinaryIO

from app.core.config import Settings
from app.core.storage import StorageFull, storage_settings
from app.core.storage.space import free_bytes, min_free_bytes

STAGE_DIR = ".shop-import"
STAGE_HOURS = 2
TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")
_COPY_CHUNK = 1024 * 1024


def _owner(club_id: str, user_id: str | None) -> str:
    return hashlib.sha256(f"{club_id}:{user_id}".encode()).hexdigest()[:16]


def _remove(path: Path) -> None:
    # Best effort: a file still open elsewhere (Windows) goes with the next clean-up.
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _expired(path: Path, now: float) -> bool:
    try:
        return path.stat().st_mtime < now - STAGE_HOURS * 3600
    except OSError:
        return False


def purge_staged(data_dir: Path, now: float | None = None) -> int:
    """Remove every archive (and unfinished copy) older than two hours; how many."""
    folder = data_dir / STAGE_DIR
    if not folder.is_dir():
        return 0
    moment = time.time() if now is None else now
    removed = 0
    for path in folder.iterdir():
        if path.suffix in (".zip", ".tmp") and _expired(path, moment):
            _remove(path)
            removed += 1
    return removed


def drop_staged(data_dir: Path, club_id: str, user_id: str | None) -> None:
    """Remove what this user keeps for this club."""
    folder = data_dir / STAGE_DIR
    if folder.is_dir():
        for path in folder.glob(f"{_owner(club_id, user_id)}-*"):
            _remove(path)


def stage_zip(
    settings: Settings, club_id: str, user_id: str | None, source: BinaryIO, size: int
) -> str:
    """Keep an uploaded archive of ``size`` bytes until "apply"; returns its token. The
    user's previous archive is replaced. ``StorageFull`` when the disk has no room for
    it (the same guard as for every upload)."""
    data_dir = settings.data_dir
    purge_staged(data_dir)
    drop_staged(data_dir, club_id, user_id)
    minimum = min_free_bytes(settings)
    if minimum > 0:
        free = free_bytes(settings)
        if free is not None and free - size < minimum:
            raise StorageFull()
    folder = data_dir / STAGE_DIR
    token = secrets.token_urlsafe(24)
    path = folder / f"{_owner(club_id, user_id)}-{token}.zip"
    tmp = path.with_suffix(".tmp")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        source.seek(0)
        with tmp.open("wb") as out:
            shutil.copyfileobj(source, out, _COPY_CHUNK)
        os.replace(tmp, path)
    except OSError as exc:
        _remove(tmp)
        if exc.errno == errno.ENOSPC:
            raise StorageFull() from None
        raise
    return token


def staged_zip(data_dir: Path, club_id: str, user_id: str | None, token: str) -> Path | None:
    """The archive kept by ``stage_zip`` for this user in this club, or None: no such
    token, another user's, or older than two hours (then it is removed)."""
    if not TOKEN.fullmatch(token):
        return None
    path = data_dir / STAGE_DIR / f"{_owner(club_id, user_id)}-{token}.zip"
    if not path.is_file():
        return None
    if _expired(path, time.time()):
        _remove(path)
        return None
    return path


def cleanup_job() -> None:
    """Scheduled: archives nobody applied or cancelled do not stay on the disk."""
    purge_staged(storage_settings().data_dir)
