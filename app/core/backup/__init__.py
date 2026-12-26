"""Backups of the ``data/`` directory: create, list, restore, schedule.

See ``docs/backup-restore.md``. Core only; modules (e.g. the dashboard widget) read the
backup health through :func:`current_health`.
"""

from __future__ import annotations

from app.core.backup import keys
from app.core.backup.scheduler import start_backup_scheduler, stop_backup_scheduler
from app.core.backup.service import (
    BACKUP_CREATED_EXTENSION_POINT,
    BackupDamaged,
    BackupError,
    BackupFromNewerVersion,
    BackupHealth,
    BackupInfo,
    BackupKeyNeeded,
    BackupLocked,
    DatabaseDamaged,
    DatabaseInUse,
    UnsupportedDatabase,
    apply_retention,
    create_backup,
    decrypt_backup,
    find_key,
    get_backup,
    get_health,
    is_damaged,
    is_supported,
    is_valid_backup_name,
    list_backups,
    needed_key,
    read_status,
    restore_backup,
    verify_backup,
)
from app.core.config import Settings
from app.core.models import Club

__all__ = [
    "BACKUP_CREATED_EXTENSION_POINT",
    "BackupDamaged",
    "BackupError",
    "BackupFromNewerVersion",
    "BackupHealth",
    "BackupInfo",
    "BackupKeyNeeded",
    "BackupLocked",
    "DatabaseDamaged",
    "DatabaseInUse",
    "UnsupportedDatabase",
    "apply_retention",
    "configure_backups",
    "create_backup",
    "current_health",
    "current_success",
    "decrypt_backup",
    "encryption_state",
    "find_key",
    "get_backup",
    "get_health",
    "is_damaged",
    "is_supported",
    "list_backups",
    "needed_key",
    "read_status",
    "restore_backup",
    "second_copy_behind",
    "start_backup_scheduler",
    "stop_backup_scheduler",
    "verify_backup",
]

_settings: Settings | None = None


def configure_backups(settings: Settings) -> None:
    """Remember the active settings (like ``configure_storage``) for :func:`current_health`."""
    global _settings
    _settings = settings


def current_health() -> BackupHealth | None:
    """Backup health of the configured instance; ``None`` before ``configure_backups``."""
    return get_health(_settings) if _settings is not None else None


def encryption_state(club: Club | None) -> str:
    """The state of the encryption of the configured instance (``keys.state``), by its
    first club (``mirror.primary_club``)."""
    if _settings is None:
        return keys.OFF
    return keys.state(keys.load(_settings), club)


def second_copy_behind(club: Club | None) -> bool:
    """The second place of the configured instance lacks the newest backups
    (``mirror.behind``); False where no place is chosen."""
    from app.core.backup import mirror

    return _settings is not None and mirror.behind(_settings, club)


def current_success(health: BackupHealth | None) -> BackupInfo | None:
    """Locate the recorded success, never a different ZIP left in the same folder."""
    if not _settings or not health or not health.last_success_at or not health.status:
        return None
    status = health.status
    prefix = "" if status.get("ok") else "last_success_"
    name = status.get(prefix + "file")
    size = status.get(prefix + "size")
    if not isinstance(name, str) or not is_valid_backup_name(name):
        return None
    path = _settings.backups_dir / name
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            return None
    except OSError:
        return None
    return BackupInfo(name, path, size, health.last_success_at)
