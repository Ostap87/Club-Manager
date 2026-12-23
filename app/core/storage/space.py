"""Disk space of the ``data/`` directory: free space, thresholds and a size breakdown.

Used by the upload guard in :class:`app.core.storage.ObservedStorage` (fresh numbers on
every write: ``shutil.disk_usage`` is a single cheap system call) and by the storage
monitor pages (:func:`space_status` is cached for a few minutes; :func:`breakdown` walks
the directory tree and is meant for the admin page and daily jobs only).

No database access, so it works before the database exists and in the CLI.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from app.core.config import Settings

STATUS_TTL_SECONDS = 300
MB = 1024 * 1024


class DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def _system_disk_usage(path: Path) -> DiskUsage:
    u = shutil.disk_usage(path)
    return DiskUsage(u.total, u.used, u.free)


# Replaceable in tests (a fake disk).
disk_usage_provider: Callable[[Path], DiskUsage] = _system_disk_usage


def _existing(path: Path) -> Path:
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def disk_usage(settings: Settings) -> DiskUsage | None:
    try:
        return disk_usage_provider(_existing(settings.data_dir.resolve()))
    except OSError:
        return None


def free_bytes(settings: Settings) -> int | None:
    usage = disk_usage(settings)
    return usage.free if usage else None


def min_free_bytes(settings: Settings) -> int:
    return max(0, settings.storage_min_free_mb) * MB


@dataclass(frozen=True)
class SpaceStatus:
    """``level``: ``ok``, ``warn`` (below the warning percentage) or ``critical`` (below
    the hard minimum: uploads are refused), or ``unknown``."""

    level: str
    total: int = 0
    used: int = 0
    free: int = 0
    checked_at: float = 0.0

    @property
    def free_percent(self) -> float:
        return round(self.free * 100 / self.total, 1) if self.total else 0.0

    @property
    def used_percent(self) -> float:
        return round(100 - self.free_percent, 1) if self.total else 0.0

    @property
    def low(self) -> bool:
        return self.level in ("warn", "critical")


def evaluate(settings: Settings, usage: DiskUsage | None) -> SpaceStatus:
    if usage is None or usage.total <= 0:
        return SpaceStatus("unknown", checked_at=time.time())
    minimum = min_free_bytes(settings)
    if minimum and usage.free < minimum:
        level = "critical"
    elif usage.free * 100 / usage.total < settings.storage_warn_percent:
        level = "warn"
    else:
        level = "ok"
    return SpaceStatus(level, usage.total, usage.used, usage.free, time.time())


_cache: dict[str, SpaceStatus] = {}
_cache_lock = threading.Lock()


def space_status(settings: Settings, *, fresh: bool = False) -> SpaceStatus:
    """Disk status of ``data/``, cached for :data:`STATUS_TTL_SECONDS` per data dir."""
    cache_key = str(settings.data_dir)
    with _cache_lock:
        cached = _cache.get(cache_key)
        if not fresh and cached and 0 <= time.time() - cached.checked_at < STATUS_TTL_SECONDS:
            return cached
    status = evaluate(settings, disk_usage(settings))
    with _cache_lock:
        _cache[cache_key] = status
    return status


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ---- breakdown -------------------------------------------------------------------------


@dataclass
class AreaUsage:
    bytes: int = 0
    files: int = 0


@dataclass
class Breakdown:
    database: int = 0  # database file(s), including -wal and -shm
    uploads: int = 0
    uploads_files: int = 0
    backups: int = 0
    backups_files: int = 0
    other: int = 0
    # Upload areas (photos, medical, ...) of the club the breakdown was made for.
    areas: dict[str, AreaUsage] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return self.database + self.uploads + self.backups + self.other


def _tree(path: Path) -> tuple[int, int]:
    size = files = 0
    if not path.is_dir():
        return 0, 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                size += (Path(root) / name).stat().st_size
                files += 1
            except OSError:
                continue
    return size, files


def breakdown(settings: Settings, club_id: str | None = None) -> Breakdown:
    """Sizes under ``data/``. ``areas`` covers ``uploads/<club_id>/`` only (one club)."""
    data = settings.data_dir
    out = Breakdown()
    if not data.is_dir():
        return out
    db_names = {"scm.db", "scm.db-wal", "scm.db-shm", "scm.db-journal"}
    for entry in data.iterdir():
        try:
            if entry.is_file():
                if entry.name in db_names:
                    out.database += entry.stat().st_size
                else:
                    out.other += entry.stat().st_size
            elif entry.name == "uploads":
                out.uploads, out.uploads_files = _tree(entry)
            elif entry.name == "backups":
                out.backups, out.backups_files = _tree(entry)
            else:
                out.other += _tree(entry)[0]
        except OSError:
            continue
    if club_id:
        club_dir = settings.uploads_dir / club_id
        if club_dir.is_dir():
            for area in sorted(p for p in club_dir.iterdir() if p.is_dir()):
                size, files = _tree(area)
                out.areas[area.name] = AreaUsage(size, files)
    return out


# ---- shared helpers for pages --------------------------------------------------------

# Extension point: callables ``fn(session, club_id) -> QuotaInfo | None`` reporting the
# space of a connected cloud (from cached numbers: no network I/O).
QUOTA_EXTENSION_POINT = "storage.quota"
CLOUD_LOW_PERCENT = 5.0


@dataclass(frozen=True)
class QuotaInfo:
    provider_label_key: str
    used: int
    total: int | None  # None: unlimited / unknown
    checked_at: float | None = None
    account: str | None = None

    @property
    def free(self) -> int | None:
        return None if self.total is None else max(0, self.total - self.used)

    @property
    def used_percent(self) -> float:
        return round(self.used * 100 / self.total, 1) if self.total else 0.0

    @property
    def low(self) -> bool:
        free, total = self.free, self.total
        if not total or free is None:
            return False
        return free * 100 / total < CLOUD_LOW_PERCENT


_UNITS = (
    "storage.unit.b",
    "storage.unit.kb",
    "storage.unit.mb",
    "storage.unit.gb",
    "storage.unit.tb",
)


def format_size(size: int | float | None, gettext: Callable[[str], str]) -> str:
    """``1536`` -> ``"1,5 КБ"`` (unit names from the ``storage.unit.*`` i18n keys)."""
    value = float(size or 0)
    unit = 0
    while value >= 1024 and unit < len(_UNITS) - 1:
        value /= 1024
        unit += 1
    number = f"{value:.0f}" if unit == 0 or value >= 100 else f"{value:.1f}".replace(".", ",")
    return f"{number} {gettext(_UNITS[unit])}"
