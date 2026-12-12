"""Backups of the ``data/`` directory: create, list, restore, schedule.

See ``docs/backup-restore.md``. Core only; modules (e.g. the dashboard widget) read the
backup health through :func:`current_health`.
"""

from __future__ import annotations

from app.core.backup.scheduler import start_backup_scheduler, stop_backup_scheduler
from app.core.backup.service import (
    BACKUP_CREATED_EXTENSION_POINT,
    BackupError,
    BackupHealth,
    BackupInfo,
    BackupLocked,
    UnsupportedDatabase,
    apply_retention,
    create_backup,
    get_backup,
    get_health,
    list_backups,
    read_status,
    restore_backup,
    verify_backup,
)
from app.core.config import Settings

__all__ = [
    "BACKUP_CREATED_EXTENSION_POINT",
    "BackupError",
    "BackupHealth",
    "BackupInfo",
    "BackupLocked",
    "UnsupportedDatabase",
    "apply_retention",
    "configure_backups",
    "create_backup",
    "current_health",
    "get_backup",
    "get_health",
    "list_backups",
    "read_status",
    "restore_backup",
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
