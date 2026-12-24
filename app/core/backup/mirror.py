"""A second copy of every backup in a folder the installation's owner chooses: another
disk, a USB drive, a network share, a folder a desktop cloud client keeps in sync.

The data directory stays the main store. In the chosen place the application makes its
own folder, ``<club> — Sport Club Manager``, and after each new backup puts into
``backups/`` there whatever local backups are missing in it (so a night without the disk
leaves no gap), keeping as many as it keeps locally. The choice (the place and the
folder made in it) lives in the settings of the installation's first club.

Copying may be slow (a network share) and must never fail or delay a backup, so a
running application does it on one worker thread, after the backup is finished and its
lock released. Without a running application (the CLI) it happens in line. The outcome
is written to the settings and shown on the page.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import threading
from collections.abc import Collection, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.backup.service import (
    BackupInfo,
    is_valid_backup_name,
    last_success_name,
    list_backups,
    moment_of,
)
from app.core.config import Settings
from app.core.db import Database, utcnow
from app.core.errors import ValidationFailed
from app.core.models import Club

log = logging.getLogger("scm.backup.mirror")

APP_FOLDER = "Sport Club Manager"
SETTINGS_KEY = "storage"  # in Club.settings
BACKUPS = "backups"
PART = ".part"
# The second place may be this much older than the local backups (a copy takes time,
# a disk may miss one night) before it is reported as behind.
BEHIND_AFTER = timedelta(days=1)
APP_ROOT = Path(__file__).resolve().parents[3]  # the application's own files
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def folder_name(club_name: str) -> str:
    """``<club> — Sport Club Manager``, safe as a folder name on Windows and Linux."""
    club = " ".join(_FORBIDDEN.sub(" ", club_name).split()).strip(". ")[:80].strip(". ")
    return f"{club} \u2014 {APP_FOLDER}" if club else APP_FOLDER


def primary_club(db: Session) -> Club | None:
    """The club the installation was set up with: it holds installation-wide choices."""
    return db.scalar(select(Club).order_by(Club.created_at, Club.id).limit(1))


@dataclass(frozen=True)
class StorageChoice:
    step: str | None  # None: the question was never answered; "done" | "skipped"
    mirror_dir: str | None  # the place the owner chose
    folder: str | None  # the application's folder made inside that place
    last_ok: datetime | None
    last_error: str | None

    @property
    def answered(self) -> bool:
        return self.step is not None


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def choice(club: Club | None) -> StorageChoice:
    data = (club.settings or {}).get(SETTINGS_KEY) if club is not None else None
    data = data if isinstance(data, dict) else {}
    place, folder = data.get("mirror_dir"), data.get("mirror_folder")
    on = isinstance(place, str) and bool(place) and isinstance(folder, str) and bool(folder)
    return StorageChoice(
        step=data.get("step") if data.get("step") in ("done", "skipped") else None,
        mirror_dir=place if on else None,
        folder=folder if on else None,
        last_ok=_parse(data.get("mirror_last_ok")),
        last_error=data.get("mirror_last_error") or None,
    )


def _store(club: Club, **changes: Any) -> None:
    current = (club.settings or {}).get(SETTINGS_KEY)
    merged = {**(current if isinstance(current, dict) else {}), **changes}
    # A new dict: the JSON column is not change-tracked in place.
    club.settings = {**(club.settings or {}), SETTINGS_KEY: merged}


# ---- choosing the place -------------------------------------------------------------------


def _same_or_inside(path: Path, parent: Path) -> bool:
    """``path`` is ``parent`` or lies in it, also when reached by another name (a share
    of the same disk, a junction, a short name)."""
    with contextlib.suppress(OSError, ValueError):
        if path.resolve().is_relative_to(parent.resolve()):
            return True
    for candidate in (path, *path.parents):
        with contextlib.suppress(OSError, ValueError):
            if candidate.exists() and os.path.samefile(candidate, parent):
                return True
    return False


def same_disk(a: Path, b: Path) -> bool | None:
    """True when both paths are on one volume (a copy there does not survive the disk);
    None when it cannot be told. A hint, not a guarantee: two partitions of one disk
    look like two disks."""
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return None


def check_place(settings: Settings, club: Club, raw: str) -> Path:
    """The folder for copies inside the place the owner typed, created and proven
    writable. Raises ``ValidationFailed`` with a key for the ``mirror_dir`` field."""

    def fail(key: str) -> ValidationFailed:
        return ValidationFailed({"mirror_dir": f"setup.storage.error.{key}"})

    text = raw.strip().strip('"')
    if not text or len(text) > 500:
        raise fail("empty")
    if text.startswith("~"):  # "home" of the service account is not what the owner means
        raise fail("relative")
    place = Path(text)
    if not place.is_absolute():
        raise fail("relative")
    try:
        exists = place.is_dir()
    except OSError:
        exists = False
    if not exists:
        raise fail("missing")
    target = place / folder_name(club.name)
    # Not among the data (the copies would be zipped into every later backup) and not
    # among the application's files (its static folder is served without signing in).
    if _same_or_inside(place, settings.data_dir) or _same_or_inside(place, APP_ROOT):
        raise fail("inside_data")
    probe = target / BACKUPS / ".write-test"
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as exc:
        raise fail("not_writable") from exc
    return target


def save_choice(settings: Settings, club: Club, raw: str) -> Path | None:
    """Remember where copies go ("" switches them off) and mark the question answered.
    The folder is created here and nowhere else: a place that later goes away is an
    error to report, not a folder to make again."""
    if not raw.strip():
        _store(
            club,
            step="done",
            mirror_dir=None,
            mirror_folder=None,
            mirror_last_ok=None,
            mirror_last_error=None,
        )
        return None
    target = check_place(settings, club, raw)
    place = raw.strip().strip('"')
    changes: dict[str, Any] = {
        "step": "done",
        "mirror_dir": place,
        "mirror_folder": str(target),
        "mirror_last_error": None,
    }
    if choice(club).folder != str(target):
        changes["mirror_last_ok"] = None
    _store(club, **changes)
    return target


def skip(club: Club) -> None:
    if not choice(club).answered:
        _store(club, step="skipped")


def mirrored(club: Club | None) -> list[str]:
    """Names of the backups in the second place, newest first."""
    folder = choice(club).folder
    if folder is None:
        return []
    try:
        names = [
            p.name
            for p in (Path(folder) / BACKUPS).iterdir()
            if p.is_file() and is_valid_backup_name(p.name)
        ]
    except OSError:
        return []
    return sorted(names, reverse=True)


# ---- copying ------------------------------------------------------------------------------


@contextlib.contextmanager
def open_session(settings: Settings) -> Iterator[Session]:
    """A short session of its own: the copy runs outside requests, on a worker thread or
    in the CLI, where there may be no application database object at all."""
    database = Database(settings.db_url)
    session = database.session()
    try:
        yield session
    finally:
        session.close()
        database.dispose()


def _is_copy(path: Path, info: BackupInfo) -> bool:
    try:
        return path.is_file() and path.stat().st_size == info.size
    except OSError:
        return False


def _copy(info: BackupInfo, folder: Path) -> None:
    """Copy one backup into ``folder`` through a temporary name, so a half-written file
    never looks like a backup. The folder must be there."""
    part = folder / (info.name + PART)
    try:
        shutil.copyfile(info.path, part)
        if part.stat().st_size != info.path.stat().st_size:
            raise OSError("short copy")
        os.replace(part, folder / info.name)
    finally:
        with contextlib.suppress(OSError):
            part.unlink()


def _prune(folder: Path, keep: int, protect: Collection[str] = ()) -> None:
    """Keep the newest ``keep`` backups by name and those named in ``protect`` (the last
    one made, which is not the newest by name when the clock of the computer is behind);
    drop leftovers of interrupted copies. Files that are not the application's are left
    alone."""
    backups = []
    for p in folder.iterdir():
        if not p.is_file():
            continue
        if p.name.endswith(PART) and is_valid_backup_name(p.name[: -len(PART)]):
            with contextlib.suppress(OSError):
                p.unlink()
        elif is_valid_backup_name(p.name):
            backups.append(p.name)
    for name in sorted(backups, reverse=True)[max(keep, 1) :]:
        if name in protect:
            continue
        with contextlib.suppress(OSError):
            (folder / name).unlink()


def _plan(settings: Settings) -> tuple[str, Path] | None:
    with open_session(settings) as db:
        club = primary_club(db)
        folder = choice(club).folder
        return (club.id, Path(folder)) if club is not None and folder else None


def _report(settings: Settings, club_id: str, folder: Path, error: str | None) -> None:
    """Write the outcome, unless the owner chose another place (or none) meanwhile. The
    settings are read again here: the copy may have taken minutes."""
    with open_session(settings) as db:
        club = db.get(Club, club_id)
        if club is None or choice(club).folder != str(folder):
            return
        if error is None:
            _store(club, mirror_last_ok=utcnow().isoformat(), mirror_last_error=None)
        else:
            _store(club, mirror_last_error=error)
        db.commit()


def mirror(
    settings: Settings, backups: Sequence[BackupInfo], *, protect: str | None = None
) -> int | None:
    """Copy the given backups (those not there yet, the newest ones the retention
    keeps) to the chosen place and record the outcome. The last backup made (``protect``
    and the last success on record) is copied and kept there whatever its name says of
    its age. Returns how many were copied; None when no place is chosen. Never raises: a
    failed copy must not fail a backup."""
    try:
        plan = _plan(settings)
    except Exception as exc:  # no database (a fresh data directory), an old schema...
        log.warning("Second copy of backups skipped: %s", type(exc).__name__)
        return None
    if plan is None:
        return None
    club_id, folder = plan
    target = folder / BACKUPS
    keep = max(settings.backup_retention_count, 1)
    copied, error = 0, None
    try:
        held = {name for name in (protect, last_success_name(settings)) if name}
        ordered = sorted(backups, key=lambda b: b.name, reverse=True)
        wanted = ordered[:keep] + [b for b in ordered[keep:] if b.name in held]
        if not target.is_dir():
            raise FileNotFoundError(target)
        for info in wanted:
            if _is_copy(target / info.name, info):
                continue
            if not info.path.is_file():  # the retention took it while the copy waited
                continue
            _copy(info, target)
            copied += 1
        _prune(target, keep, held)
    except OSError as exc:
        error = type(exc).__name__
        log.error("Copy of backups to the second place failed: %s", error)
    try:
        _report(settings, club_id, folder, error)
    except Exception as exc:
        log.error("Outcome of the second copy not recorded: %s", type(exc).__name__)
    return copied


# ---- when it runs -------------------------------------------------------------------------

_lock = threading.Lock()
_worker: ThreadPoolExecutor | None = None
_pending: list[Future[int | None]] = []


def start_worker() -> None:
    """A running application copies in the background (application start-up)."""
    global _worker
    with _lock:
        if _worker is None:
            _worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scm-backup-copy")


def stop_worker() -> None:
    """Finish what is being copied and go back to copying in line (shutdown)."""
    global _worker
    with _lock:
        worker, _worker = _worker, None
        _pending.clear()
    if worker is not None:
        worker.shutdown(wait=True)


def wait(timeout: float = 120) -> None:
    """Block until the copies asked for so far are done (tests, scripts)."""
    with _lock:
        waiting = list(_pending)
        _pending.clear()
    for future in waiting:
        future.result(timeout)


def submit(
    settings: Settings, backups: Sequence[BackupInfo], *, protect: str | None = None
) -> None:
    """Copy now, or hand the copy to the worker of a running application."""
    with _lock:
        worker = _worker
        if worker is not None:
            _pending[:] = [f for f in _pending if not f.done()]
            _pending.append(worker.submit(mirror, settings, list(backups), protect=protect))
            return
    mirror(settings, backups, protect=protect)


def on_backup_created(settings: Settings, info: BackupInfo) -> None:
    """The new backup and every other local one the second place lacks: a copy that
    failed one night (the disk was away) is made up for by the next one."""
    local = {b.name: b for b in (*list_backups(settings), info)}
    submit(settings, list(local.values()), protect=info.name)


def behind(settings: Settings, club: Club | None) -> bool:
    """The second place lacks the newest local backup, and what it has is more than a
    day older (or it has nothing, or cannot be read). Looked up each time, so it ends by
    itself once the copies are there."""
    if choice(club).folder is None:
        return False
    local = list_backups(settings)
    if not local:
        return False
    newest = local[0]
    there = mirrored(club)
    if newest.name in there:
        return False
    if not there:
        return True
    latest = moment_of(there[0])
    return latest is None or newest.created_at - latest > BEHIND_AFTER


def copy_all(settings: Settings) -> None:
    """Bring the second place up to date with the local backups ("copy now")."""
    submit(settings, list_backups(settings))
