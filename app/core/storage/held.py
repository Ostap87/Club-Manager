"""Files a form keeps while it is shown again with errors.

A form that the server refuses (a missing name, a bad date) comes back without the files
that were chosen: a browser never fills a file input in. So the router validates and
re-encodes the uploads exactly as a save would (``app.core.storage.images``: EXIF gone,
type and size checked) and keeps the result here under a random token; the page sends
back only the token in a hidden field, and the next submit takes the file from here.

The files wait in ``<data>/.held-uploads/`` - outside the uploads: not in backups, not
copied to the cloud, never served. A token is bound to the user and the club that held
it (the file name carries a hash of both), so another user or another club gets nothing
for it. A file goes once its form is saved, or two hours after it was held: on every
hold, by the scheduled job, and it is never handed out later than that. A user keeps at
most ``MAX_PER_OWNER`` files; the oldest go first.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import time
from pathlib import Path

from app.core.config import Settings
from app.core.storage import storage_settings
from app.core.storage.space import free_bytes, min_free_bytes

HELD_DIR = ".held-uploads"
HELD_HOURS = 2
MAX_PER_OWNER = 12
TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")
EXTENSIONS = frozenset({"jpg", "png", "pdf"})


def _owner(club_id: str, user_id: str) -> str:
    return hashlib.sha256(f"held:{club_id}:{user_id}".encode()).hexdigest()[:24]


def _remove(path: Path) -> None:
    # Best effort: a file still open elsewhere (Windows) goes with the next clean-up.
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _expired(path: Path, now: float) -> bool:
    try:
        return path.stat().st_mtime < now - HELD_HOURS * 3600
    except OSError:
        return True


def _mtime(path: Path) -> float:
    # A file removed meanwhile (another request, the clean-up job) sorts as the oldest.
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def purge_held(data_dir: Path, now: float | None = None) -> int:
    """Remove every held file (and unfinished copy) older than two hours; how many."""
    folder = data_dir / HELD_DIR
    if not folder.is_dir():
        return 0
    moment = time.time() if now is None else now
    removed = 0
    for path in folder.iterdir():
        if path.is_file() and _expired(path, moment):
            _remove(path)
            removed += 1
    return removed


def _find(data_dir: Path, club_id: str, user_id: str | None, token: str) -> Path | None:
    if not user_id or not TOKEN.fullmatch(token):
        return None
    folder = data_dir / HELD_DIR
    for ext in EXTENSIONS:
        path = folder / f"{_owner(club_id, user_id)}-{token}.{ext}"
        if path.is_file():
            return path
    return None


def hold(
    settings: Settings, club_id: str, user_id: str | None, data: bytes, ext: str
) -> str | None:
    """Keep already validated and re-encoded ``data``; returns its token, or None when it
    cannot be kept (no user, an unknown extension, too little disk space): the form then
    simply asks for the file again."""
    ext = ext.lower()
    if not user_id or ext not in EXTENSIONS or not data:
        return None
    data_dir = settings.data_dir
    purge_held(data_dir)
    minimum = min_free_bytes(settings)
    if minimum > 0:
        free = free_bytes(settings)
        if free is not None and free - len(data) < minimum:
            return None
    folder = data_dir / HELD_DIR
    owner = _owner(club_id, user_id)
    token = secrets.token_urlsafe(24)
    path = folder / f"{owner}-{token}.{ext}"
    tmp = folder / f"{owner}-{token}.tmp"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except OSError as exc:
        _remove(tmp)
        if exc.errno == errno.ENOSPC:
            return None
        raise
    mine = sorted(
        (p for p in folder.glob(f"{owner}-*") if p.suffix != ".tmp"),
        key=_mtime,
        reverse=True,
    )
    for old in mine[MAX_PER_OWNER:]:
        _remove(old)
    return token


def held(data_dir: Path, club_id: str, user_id: str | None, token: str) -> tuple[bytes, str] | None:
    """The bytes and extension kept under ``token`` for this user in this club, or None:
    no such token, another user's or club's, or older than two hours (then removed)."""
    path = _find(data_dir, club_id, user_id, token)
    if path is None:
        return None
    if _expired(path, time.time()):
        _remove(path)
        return None
    try:
        return path.read_bytes(), path.suffix.lstrip(".")
    except OSError:
        return None


def release(data_dir: Path, club_id: str, user_id: str | None, token: str) -> None:
    """Remove a held file once its form is saved (only the owner's own token works)."""
    path = _find(data_dir, club_id, user_id, token)
    if path is not None:
        _remove(path)


def cleanup_job() -> None:
    """Scheduled: files of forms that were never saved do not stay on the disk."""
    purge_held(storage_settings().data_dir)
