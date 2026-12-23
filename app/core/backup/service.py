"""Backup and restore of the whole ``data/`` state (SQLite database + uploads).

A backup is a single zip: ``scm.db`` (consistent snapshot taken with the SQLite online
backup API, safe while the app is running), the ``uploads/`` tree and ``manifest.json``.
``backups/`` itself and ``.secret_key`` are never included. No database tables are involved:
the last result is kept in ``data/backups/status.json``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.version import APP_VERSION

log = logging.getLogger("scm.backup")

FORMAT_VERSION = 1
DB_NAME = "scm.db"
UPLOADS_PREFIX = "uploads"
MANIFEST_NAME = "manifest.json"
STATUS_NAME = "status.json"
LOCK_NAME = ".lock"
BACKUP_RE = re.compile(r"^scm-backup-(\d{8})-(\d{6})\.zip$")
# A lock older than this is considered abandoned by a crashed process.
LOCK_STALE_SECONDS = 2 * 3600
# Health: a successful backup older than this is reported as "warn".
STALE_AFTER = timedelta(hours=48)


class BackupError(Exception):
    """A backup operation failed. The message is safe to show (no personal data)."""


class BackupLocked(BackupError):
    """Another backup or restore is already running."""


class UnsupportedDatabase(BackupError):
    """Backups are implemented for SQLite only."""


@dataclass(frozen=True)
class BackupInfo:
    name: str
    path: Path
    size: int
    created_at: datetime  # UTC
    duration_seconds: float | None = None


@dataclass(frozen=True)
class BackupHealth:
    level: str  # "ok" | "warn" | "error" | "never"
    status: dict[str, Any] | None
    last_success_at: datetime | None
    last_attempt_at: datetime | None = None


# ---- post-backup hook ---------------------------------------------------------------------

# Extension point: callables ``fn(settings, info)`` run after a backup was created
# (scheduled, web or CLI), e.g. to queue a cloud copy. They must be quick (no network I/O);
# their exceptions are logged and never fail the backup.
BACKUP_CREATED_EXTENSION_POINT = "backup.created"


def _after_backup(settings: Settings, info: BackupInfo) -> None:
    from app.core.backup import mirror
    from app.core.modules.registry import registry

    try:  # the second copy: handed to a worker thread while the application runs
        mirror.on_backup_created(settings, info)
    except Exception as e:
        log.error("Second copy of the backup failed: %s", type(e).__name__)
    for _module, hook in registry.extensions(BACKUP_CREATED_EXTENSION_POINT):
        try:
            hook(settings, info)
        except Exception as e:
            log.error("Post-backup hook failed: %s", type(e).__name__)


# ---- helpers ----------------------------------------------------------------------------


def _utcnow() -> datetime:
    return datetime.now(UTC)


def sqlite_path(settings: Settings) -> Path:
    """Path of the SQLite database file, or raise :class:`UnsupportedDatabase`."""
    url = make_url(settings.db_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise UnsupportedDatabase(
            "Built-in backups support SQLite only. For PostgreSQL use pg_dump "
            "(see docs/backup-restore.md)."
        )
    return Path(url.database)


def _name_for(moment: datetime) -> str:
    return f"scm-backup-{moment:%Y%m%d-%H%M%S}.zip"


def _created_from_name(name: str) -> datetime | None:
    m = BACKUP_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def is_valid_backup_name(name: str) -> bool:
    return _created_from_name(name) is not None


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


# ---- lock -------------------------------------------------------------------------------


@contextlib.contextmanager
def backup_lock(settings: Settings) -> Iterator[None]:
    """Cross-process lock (``data/backups/.lock``) so runs never overlap."""
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    path = settings.backups_dir / LOCK_NAME
    for _attempt in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                continue  # released between the two calls: retry
            if age > LOCK_STALE_SECONDS:
                log.warning("Removing stale backup lock (%.0f s old)", age)
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
                continue
            raise BackupLocked("Another backup or restore is already running.") from None
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            break
    else:
        raise BackupLocked("Could not acquire the backup lock.")
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


# ---- status -----------------------------------------------------------------------------


def read_status(settings: Settings) -> dict[str, Any] | None:
    path = settings.backups_dir / STATUS_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _write_status(
    settings: Settings,
    *,
    attempt: datetime,
    ok: bool,
    file: str | None,
    size: int | None,
    duration: float,
    error: str | None,
) -> None:
    previous = read_status(settings) or {}
    last_success = attempt.isoformat() if ok else previous.get("last_success_at")
    prefix = "" if previous.get("ok") else "last_success_"
    try:
        _atomic_write_json(
            settings.backups_dir / STATUS_NAME,
            {
                "last_attempt_at": attempt.isoformat(),
                "ok": ok,
                "file": file,
                "size": size,
                "duration_seconds": round(duration, 2),
                "error": error,
                "last_success_at": last_success,
                "last_success_file": file if ok else previous.get(prefix + "file"),
                "last_success_size": size if ok else previous.get(prefix + "size"),
            },
        )
    except OSError:
        log.exception("Could not write backup status")


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def get_health(settings: Settings, now: datetime | None = None) -> BackupHealth:
    """green ``ok``, amber ``warn`` (last success older than 48 h), red ``error``/``never``."""
    status = read_status(settings)
    if status is None:
        return BackupHealth("never", None, None)
    attempt = _parse_dt(status.get("last_attempt_at"))
    last_success = _parse_dt(status.get("last_success_at")) or (
        attempt if status.get("ok") else None
    )
    if not status.get("ok"):
        return BackupHealth("error", status, last_success, attempt)
    if last_success is None:
        return BackupHealth("never", status, None, attempt)
    if (now or _utcnow()) - last_success > STALE_AFTER:
        return BackupHealth("warn", status, last_success, attempt)
    return BackupHealth("ok", status, last_success, attempt)


# ---- listing and retention --------------------------------------------------------------


def list_backups(settings: Settings) -> list[BackupInfo]:
    """Backup zips, newest first."""
    d = settings.backups_dir
    if not d.is_dir():
        return []
    items: list[BackupInfo] = []
    for p in d.iterdir():
        created = _created_from_name(p.name)
        if created is None or not p.is_file():
            continue
        items.append(BackupInfo(p.name, p, p.stat().st_size, created))
    items.sort(key=lambda i: i.name, reverse=True)
    return items


def get_backup(settings: Settings, name: str) -> BackupInfo | None:
    """Look a backup up by file name (strictly validated: no path traversal possible)."""
    if not is_valid_backup_name(name):
        return None
    return next((b for b in list_backups(settings) if b.name == name), None)


def apply_retention(settings: Settings) -> list[str]:
    keep = max(1, settings.backup_retention_count)
    removed: list[str] = []
    for old in list_backups(settings)[keep:]:
        try:
            old.path.unlink()
        except OSError:
            log.warning("Could not delete old backup %s", old.name)
        else:
            removed.append(old.name)
    return removed


# ---- create -----------------------------------------------------------------------------


def _snapshot_db(src: Path, dst: Path) -> list[str]:
    """Consistent copy via the SQLite online backup API; returns alembic revisions."""
    if not src.exists():
        raise BackupError("Database file not found.")
    source = sqlite3.connect(src, timeout=30)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    check = sqlite3.connect(dst)
    try:
        try:
            rows = check.execute("SELECT version_num FROM alembic_version").fetchall()
        except sqlite3.OperationalError:
            rows = []
    finally:
        check.close()
    return sorted(str(r[0]) for r in rows)


def _iter_uploads(root: Path) -> Iterator[tuple[Path, str]]:
    if not root.is_dir():
        return
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            yield p, f"{UPLOADS_PREFIX}/{p.relative_to(root).as_posix()}"


def _free_name(settings: Settings, moment: datetime) -> tuple[str, datetime]:
    """File name for ``moment``; bump by one second if taken (keeps names ordered)."""
    while (settings.backups_dir / _name_for(moment)).exists():
        moment += timedelta(seconds=1)
    return _name_for(moment), moment


def _build_zip(settings: Settings, snapshot: Path, revisions: list[str], part: Path) -> None:
    uploads = [(p, arc) for p, arc in _iter_uploads(settings.uploads_dir)]
    files_written = 0
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(snapshot, DB_NAME)
        for p, arc in uploads:
            try:
                zf.write(p, arc)
            except FileNotFoundError:  # deleted while we were archiving
                continue
            files_written += 1
        manifest = {
            "format_version": FORMAT_VERSION,
            "app_version": APP_VERSION,
            "created_at": _utcnow().isoformat(),
            "alembic_revisions": revisions,
            "file_count": files_written,
            "db_size": snapshot.stat().st_size,
        }
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))


def create_backup(settings: Settings) -> BackupInfo:
    """Create ``data/backups/scm-backup-YYYYMMDD-HHMMSS.zip`` and apply retention."""
    db_path = sqlite_path(settings)
    settings.ensure_dirs()
    with backup_lock(settings):
        started = time.monotonic()
        attempt = _utcnow()
        part: Path | None = None
        try:
            name, moment = _free_name(settings, attempt.replace(microsecond=0))
            final = settings.backups_dir / name
            part = final.with_name(final.name + ".part")
            with tempfile.TemporaryDirectory(dir=settings.backups_dir, prefix=".tmp-") as tmp:
                snapshot = Path(tmp) / DB_NAME
                revisions = _snapshot_db(db_path, snapshot)
                _build_zip(settings, snapshot, revisions, part)
            os.replace(part, final)
            part = None
            duration = time.monotonic() - started
            info = BackupInfo(name, final, final.stat().st_size, moment, round(duration, 2))
            apply_retention(settings)
            _write_status(
                settings,
                attempt=attempt,
                ok=True,
                file=name,
                size=info.size,
                duration=duration,
                error=None,
            )
            log.info("Backup created: %s (%d bytes)", name, info.size)
            _after_backup(settings, info)
            return info
        except BaseException as exc:
            if part is not None:
                with contextlib.suppress(OSError):
                    part.unlink()
            # Never store exception text from the OS/DB: it may contain paths or data.
            message = str(exc) if isinstance(exc, BackupError) else type(exc).__name__
            _write_status(
                settings,
                attempt=attempt,
                ok=False,
                file=None,
                size=None,
                duration=time.monotonic() - started,
                error=message[:200],
            )
            log.exception("Backup failed")
            if isinstance(exc, BackupError | KeyboardInterrupt | SystemExit):
                raise
            raise BackupError(f"Backup failed ({type(exc).__name__}).") from exc


# ---- restore ----------------------------------------------------------------------------


def _safe_member(name: str) -> bool:
    if name.startswith(("/", "\\")) or "\\" in name or ":" in name.split("/")[0]:
        return False
    return ".." not in name.split("/")


def _extract(zf: zipfile.ZipFile, dest: Path, *, only_db: bool = False) -> None:
    """Extract ``scm.db`` and ``uploads/**`` only, never trusting member paths. With
    ``only_db`` every path is still checked, but the uploads are not written."""
    for info in zf.infolist():
        name = info.filename
        if info.is_dir() or name == MANIFEST_NAME:
            continue
        if not _safe_member(name):
            raise BackupError("Backup contains an unsafe file path.")
        if name != DB_NAME and not name.startswith(f"{UPLOADS_PREFIX}/"):
            continue  # ignore anything unexpected
        if only_db and name != DB_NAME:
            continue
        target = (dest / name).resolve()
        if not target.is_relative_to(dest.resolve()):
            raise BackupError("Backup contains an unsafe file path.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)


def read_manifest(zip_path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            data = json.loads(zf.read(MANIFEST_NAME))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise BackupError("Not a valid SCM backup (manifest.json is missing).") from e
    if not isinstance(data, dict):
        raise BackupError("Not a valid SCM backup (bad manifest).")
    return data


def verify_backup(zip_path: Path) -> dict[str, Any]:
    """Validate a backup zip without touching live data; returns its manifest."""
    manifest = read_manifest(zip_path)
    if int(manifest.get("format_version", 0)) != FORMAT_VERSION:
        raise BackupError("Unsupported backup format version.")
    with zipfile.ZipFile(zip_path) as zf:
        if zf.testzip() is not None:
            raise BackupError("Backup archive is corrupted.")
        if DB_NAME not in zf.namelist():
            raise BackupError("Backup does not contain the database.")
        with tempfile.TemporaryDirectory(prefix="scm-verify-") as tmp:
            _extract(zf, Path(tmp), only_db=True)  # testzip has read the files already
            _integrity_check(Path(tmp) / DB_NAME)
    return manifest


def _integrity_check(db: Path) -> None:
    try:
        conn = sqlite3.connect(db)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError as e:
        raise BackupError("Database in the backup is not a valid SQLite file.") from e
    if result != [("ok",)]:
        raise BackupError("Database in the backup failed the integrity check.")


def restore_backup(settings: Settings, zip_path: Path) -> Path:
    """Replace the live database and uploads with the ones from ``zip_path``.

    The previous ``scm.db*`` and ``uploads/`` are moved to
    ``data/restore-previous-<timestamp>/`` (never deleted). The server must be stopped.
    Returns the directory holding the previous data.
    """
    db_path = sqlite_path(settings)
    if not zip_path.is_file():
        raise BackupError("Backup file not found.")
    settings.ensure_dirs()
    with backup_lock(settings):
        verify_backup(zip_path)
        stage = Path(tempfile.mkdtemp(prefix=".restore-tmp-", dir=settings.data_dir))
        previous = settings.data_dir / f"restore-previous-{_utcnow():%Y%m%d-%H%M%S}"
        n = 1
        while previous.exists():
            n += 1
            previous = settings.data_dir / f"restore-previous-{_utcnow():%Y%m%d-%H%M%S}-{n}"
        moved: list[tuple[Path, Path]] = []
        try:
            with zipfile.ZipFile(zip_path) as zf:
                _extract(zf, stage)
            previous.mkdir()
            live = [
                db_path,
                db_path.with_name(db_path.name + "-wal"),
                db_path.with_name(db_path.name + "-shm"),
                settings.uploads_dir,
            ]
            for item in live:
                if item.exists():
                    dest = previous / item.name
                    shutil.move(str(item), str(dest))
                    moved.append((item, dest))
            db_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(stage / DB_NAME), str(db_path))
            new_uploads = stage / UPLOADS_PREFIX
            if new_uploads.is_dir():
                shutil.move(str(new_uploads), str(settings.uploads_dir))
            else:
                settings.uploads_dir.mkdir(parents=True, exist_ok=True)
        except BaseException as exc:
            # Put everything back so a failed restore leaves the instance as it was.
            for original, backup_copy in reversed(moved):
                with contextlib.suppress(OSError):
                    if original.is_dir():
                        shutil.rmtree(original)
                    elif original.exists():
                        original.unlink()
                    shutil.move(str(backup_copy), str(original))
            if isinstance(exc, BackupError):
                raise
            if isinstance(exc, PermissionError):
                raise BackupError(
                    "Restore failed: a data file is in use. Stop the server and try again."
                ) from exc
            raise BackupError(f"Restore failed ({type(exc).__name__}).") from exc
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        log.info("Restore finished; previous data kept in %s", previous.name)
        return previous
