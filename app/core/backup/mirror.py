"""A second copy of every backup in a folder the installation's owner chooses: another
disk, a USB drive, a network share, a folder a desktop cloud client keeps in sync.

The data directory stays the main store. In the chosen place the application makes its
own folder, ``<club> — Sport Club Manager``, and puts each new backup into
``backups/`` there, keeping as many as it keeps locally. The choice lives in the
settings of the installation's first club.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.backup.service import BackupInfo, is_valid_backup_name, list_backups
from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.core.errors import ValidationFailed
from app.core.models import Club

log = logging.getLogger("scm.backup.mirror")

APP_FOLDER = "Sport Club Manager"
SETTINGS_KEY = "storage"  # in Club.settings
BACKUPS = "backups"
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
    mirror_dir: str | None  # the place the owner chose (the folder is made inside it)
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
    place = data.get("mirror_dir")
    return StorageChoice(
        step=data.get("step") if data.get("step") in ("done", "skipped") else None,
        mirror_dir=place if isinstance(place, str) and place else None,
        last_ok=_parse(data.get("mirror_last_ok")),
        last_error=data.get("mirror_last_error") or None,
    )


def _store(club: Club, **changes: Any) -> None:
    current = (club.settings or {}).get(SETTINGS_KEY)
    merged = {**(current if isinstance(current, dict) else {}), **changes}
    # A new dict: the JSON column is not change-tracked in place.
    club.settings = {**(club.settings or {}), SETTINGS_KEY: merged}


def target_dir(club: Club, place: str) -> Path:
    return Path(place) / folder_name(club.name)


def _inside(path: Path, parent: Path) -> bool:
    with contextlib.suppress(OSError, ValueError):
        return path.resolve().is_relative_to(parent.resolve())
    return False


def same_disk(a: Path, b: Path) -> bool | None:
    """True when both paths are on one volume (a copy there does not survive the disk);
    None when it cannot be told."""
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
    place = Path(text).expanduser()
    if not place.is_absolute():
        raise fail("relative")
    if not place.is_dir():
        raise fail("missing")
    target = place / folder_name(club.name)
    if _inside(target, settings.data_dir):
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
    """Remember where copies go ("" switches them off) and mark the question answered."""
    if not raw.strip():
        _store(club, step="done", mirror_dir=None, mirror_last_ok=None, mirror_last_error=None)
        return None
    target = check_place(settings, club, raw)
    place = str(Path(raw.strip().strip('"')).expanduser())
    previous = choice(club).mirror_dir
    changes: dict[str, Any] = {"step": "done", "mirror_dir": place, "mirror_last_error": None}
    if previous != place:
        changes["mirror_last_ok"] = None
    _store(club, **changes)
    return target


def skip(club: Club) -> None:
    if not choice(club).answered:
        _store(club, step="skipped")


def _copy(source: Path, folder: Path) -> None:
    """Copy one backup into ``folder`` through a temporary name, so a half-written file
    never looks like a backup."""
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / (source.name + ".part")
    try:
        shutil.copyfile(source, part)
        os.replace(part, folder / source.name)
    finally:
        with contextlib.suppress(OSError):
            part.unlink()


def _prune(folder: Path, keep: int) -> None:
    names = sorted(
        (p.name for p in folder.iterdir() if p.is_file() and is_valid_backup_name(p.name)),
        reverse=True,
    )
    for name in names[max(keep, 1) :]:
        with contextlib.suppress(OSError):
            (folder / name).unlink()


def mirror(settings: Settings, backups: list[BackupInfo]) -> int | None:
    """Copy the given backups (those not there yet) to the chosen place and record the
    outcome. Returns how many were copied; None when no place is chosen. Never raises:
    a failed copy must not fail the backup itself."""
    db = get_db().session()
    try:
        club = primary_club(db)
        place = choice(club).mirror_dir
        if club is None or place is None:
            return None
        folder = target_dir(club, place) / BACKUPS
        copied = 0
        try:
            for info in backups:
                if not (folder / info.name).is_file():
                    _copy(info.path, folder)
                    copied += 1
            _prune(folder, settings.backup_retention_count)
        except OSError as exc:
            log.error("Copy of backups to the second place failed: %s", type(exc).__name__)
            _store(club, mirror_last_error=type(exc).__name__)
        else:
            _store(club, mirror_last_ok=utcnow().isoformat(), mirror_last_error=None)
        db.commit()
        return copied
    except Exception as exc:  # the database or the folder are in trouble: log, go on
        log.error("Copy of backups to the second place failed: %s", type(exc).__name__)
        db.rollback()
        return 0
    finally:
        db.close()


def on_backup_created(settings: Settings, info: BackupInfo) -> None:
    mirror(settings, [info])


def mirror_all(settings: Settings) -> int | None:
    """Bring the second place up to date with the local backups ("copy now")."""
    return mirror(settings, list_backups(settings))


def mirrored(club: Club | None) -> list[str]:
    """Names of the backups in the second place, newest first."""
    place = choice(club).mirror_dir
    if club is None or place is None:
        return []
    folder = target_dir(club, place) / BACKUPS
    try:
        names = [p.name for p in folder.iterdir() if p.is_file() and is_valid_backup_name(p.name)]
    except OSError:
        return []
    return sorted(names, reverse=True)
