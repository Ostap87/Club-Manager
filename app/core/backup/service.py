"""Backup and restore of the whole ``data/`` state (SQLite database + uploads).

A backup is a single zip: ``scm.db`` (consistent snapshot taken with the SQLite online
backup API, safe while the app is running), the ``uploads/`` tree and ``manifest.json``.
``backups/`` itself, ``.secret_key`` and the backup keys are never included. No database
tables are involved: the last result is kept in ``data/backups/status.json``.

When the owner turned encryption on (``app.core.backup.keys``), the same zip is written
straight into an encrypted file (``app.core.sealed``) with the ending ``.scmenc``: its plain
bytes never touch the disk. Plain and encrypted backups live side by side everywhere: in the
list, the retention, the second copy, the cloud and the restore, which looks at what the
file is, not at its name.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

from sqlalchemy.engine import make_url

from app.core import sealed
from app.core.backup import keys
from app.core.backup.keys import BackupKey
from app.core.config import Settings
from app.core.version import APP_VERSION

log = logging.getLogger("scm.backup")

FORMAT_VERSION = 1
DB_NAME = "scm.db"
UPLOADS_PREFIX = "uploads"
MANIFEST_NAME = "manifest.json"
STATUS_NAME = "status.json"
LOCK_NAME = ".lock"
PLAIN_SUFFIX = ".zip"
# Not ".enc": that is the ending of the cloud copies, which another key opens.
SEALED_SUFFIX = ".scmenc"
SEALED_MAGIC = b"SCMB1"
BACKUP_RE = re.compile(r"^scm-backup-(\d{8})-(\d{6})\.(?:zip|scmenc)$")
# Working folders inside the data directory; what a crash left there is swept away.
TMP_PREFIX = ".backup-tmp-"
RESTORE_PREFIX = ".restore-tmp-"
# A check does not take the lock (it may run next to the nightly backup), so its folder is
# removed only when it is too old to be in use.
CHECK_PREFIX = ".check-tmp-"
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


class BackupDamaged(BackupError):
    """An encrypted backup whose beginning is not readable: no key can open it."""

    def __init__(self) -> None:
        super().__init__(
            "The backup file is damaged: its beginning is not that of an encrypted backup. "
            "Use another copy of it or another backup."
        )


class BackupKeyNeeded(BackupError):
    """The backup is encrypted and none of the keys at hand opens it."""

    def __init__(self, needed: str, given: Iterable[BackupKey] = ()) -> None:
        self.needed = needed  # the number of the key the file was encrypted with
        numbers = ", ".join(k.number for k in given)
        super().__init__(
            f"Wrong recovery key: this backup needs the key number {needed}, "
            f"the key given is number {numbers}."
            if numbers
            else f"This backup is encrypted. Its recovery key (number {needed}) is needed."
        )


@dataclass(frozen=True)
class BackupInfo:
    name: str
    path: Path
    size: int
    created_at: datetime  # UTC
    duration_seconds: float | None = None

    @property
    def encrypted(self) -> bool:
        return self.name.endswith(SEALED_SUFFIX)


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


def is_supported(settings: Settings) -> bool:
    """Whether the built-in backups work with this database."""
    try:
        sqlite_path(settings)
    except UnsupportedDatabase:
        return False
    return True


def _name_for(moment: datetime, suffix: str = PLAIN_SUFFIX) -> str:
    return f"scm-backup-{moment:%Y%m%d-%H%M%S}{suffix}"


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
    """green ``ok``, amber ``warn`` (last success older than 48 h, or dated as far ahead by
    a clock that was wrong: it proves nothing), red ``error``/``never``."""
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
    if abs((now or _utcnow()) - last_success) > STALE_AFTER:
        return BackupHealth("warn", status, last_success, attempt)
    return BackupHealth("ok", status, last_success, attempt)


# ---- listing and retention --------------------------------------------------------------


def list_backups(settings: Settings) -> list[BackupInfo]:
    """Backups, plain and encrypted, newest first."""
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


def _free_name(settings: Settings, moment: datetime, suffix: str) -> tuple[str, datetime]:
    """File name for ``moment``; bump by one second if taken (keeps names ordered)."""
    while any(
        (settings.backups_dir / _name_for(moment, s)).exists()
        for s in (PLAIN_SUFFIX, SEALED_SUFFIX)
    ):
        moment += timedelta(seconds=1)
    return _name_for(moment, suffix), moment


@contextlib.contextmanager
def _output(part: Path, key: BackupKey | None) -> Iterator[IO[bytes]]:
    """The file a backup is written into; with a key only encrypted bytes reach it."""
    with part.open("wb") as out:
        if key is None:
            yield out
            return
        writer = sealed.SealedWriter(out, key.secret, SEALED_MAGIC)
        yield writer  # type: ignore[misc]
        writer.finish()  # not after an error: an unfinished file is never a valid one


def _build_zip(
    settings: Settings,
    snapshot: Path,
    revisions: list[str],
    part: Path,
    key: BackupKey | None = None,
) -> None:
    uploads = [(p, arc) for p, arc in _iter_uploads(settings.uploads_dir)]
    files_written = 0
    with _output(part, key) as out, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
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


# A leftover this old belongs to nobody: a copy to or from the cloud takes less.
_LEFTOVER_SECONDS = 24 * 3600


def _sweep(settings: Settings) -> None:
    """Remove what an interrupted run left: a half-written backup, the snapshot of the
    database, unpacked files. Under the backup lock, so nobody is using them."""
    found = [
        *settings.data_dir.glob(TMP_PREFIX + "*"),
        *settings.data_dir.glob(RESTORE_PREFIX + "*"),
        *settings.backups_dir.glob(".tmp-*"),  # versions before 1.4
        *(p for p in settings.backups_dir.glob("*.part") if is_valid_backup_name(p.stem)),
    ]
    # The cloud module and a check do not take the lock.
    for p in [
        *settings.backups_dir.glob(".cloud-*"),
        *settings.data_dir.glob(CHECK_PREFIX + "*"),
    ]:
        with contextlib.suppress(OSError):
            if time.time() - p.stat().st_mtime > _LEFTOVER_SECONDS:
                found.append(p)
    for p in found:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                p.unlink()


def sweep_leftovers(settings: Settings) -> None:
    """The same at the start of the application, unless a backup is running."""
    with contextlib.suppress(BackupLocked, OSError), backup_lock(settings):
        _sweep(settings)


def create_backup(settings: Settings) -> BackupInfo:
    """Create ``data/backups/scm-backup-YYYYMMDD-HHMMSS.zip`` (``.scmenc`` when
    encryption is on) and apply retention."""
    db_path = sqlite_path(settings)
    settings.ensure_dirs()
    with backup_lock(settings):
        started = time.monotonic()
        attempt = _utcnow()
        part: Path | None = None
        try:
            _sweep(settings)
            try:
                key = keys.active_for_backup(settings)
            except OSError as e:
                raise BackupError(
                    "The file of the backup keys cannot be read: no backup was made, "
                    "because it would not be encrypted."
                ) from e
            suffix = SEALED_SUFFIX if key is not None else PLAIN_SUFFIX
            name, moment = _free_name(settings, attempt.replace(microsecond=0), suffix)
            final = settings.backups_dir / name
            part = final.with_name(final.name + ".part")
            with tempfile.TemporaryDirectory(dir=settings.data_dir, prefix=TMP_PREFIX) as tmp:
                snapshot = Path(tmp) / DB_NAME
                revisions = _snapshot_db(db_path, snapshot)
                _build_zip(settings, snapshot, revisions, part, key)
            if key is not None:
                # It opens with the key before an older backup makes room for it.
                read_manifest(part, key)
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


def _sealed_key_id(path: Path) -> str | None:
    """The id of the key an encrypted backup needs; None for any other file."""
    try:
        with path.open("rb") as fh:
            head = fh.read(sealed.HEADER_LEN)
    except OSError:
        return None
    if len(head) != sealed.HEADER_LEN or not head.startswith(SEALED_MAGIC):
        return None
    return head[sealed.MAGIC_LEN : sealed.MAGIC_LEN + sealed.KEY_ID_LEN].hex()


def needed_key(path: Path) -> str | None:
    """The number of the key an encrypted backup needs; None for a plain one."""
    key_id = _sealed_key_id(path)
    return keys.key_number(key_id) if key_id is not None else None


def is_damaged(path: Path) -> bool:
    """The file is named as an encrypted backup and is neither one nor a plain zip."""
    if not path.name.endswith(SEALED_SUFFIX) or _sealed_key_id(path) is not None:
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(4) != b"PK\x03\x04"
    except OSError:  # not readable now: nothing is known about its content
        return False


def find_key(
    path: Path, typed: Iterable[BackupKey] = (), known: Iterable[BackupKey] = ()
) -> BackupKey | None:
    """The key that opens ``path``; None for a plain backup. ``BackupKeyNeeded`` (which
    names the ``typed`` keys, when there are any) when none does; ``BackupDamaged`` when an
    encrypted backup has lost its beginning."""
    key_id = _sealed_key_id(path)
    if key_id is None:
        if is_damaged(path):
            raise BackupDamaged
        return None
    given = list(typed)
    for key in (*given, *known):
        if key.id == key_id:
            return key
    raise BackupKeyNeeded(keys.key_number(key_id), given)


@contextlib.contextmanager
def open_archive(path: Path, key: BackupKey | None = None) -> Iterator[zipfile.ZipFile]:
    """The zip inside a backup, read in place: with a ``key`` (``find_key``) nothing is
    decrypted to the disk. A file that fails its checks is a ``BackupError``."""
    if key is None:
        with zipfile.ZipFile(path) as zf:
            yield zf
        return
    try:
        with path.open("rb") as fh:
            reader = sealed.SealedReader(fh, key.secret, SEALED_MAGIC)
            with io.BufferedReader(reader) as plain, zipfile.ZipFile(plain) as zf:
                yield zf
    except sealed.CryptoError as e:
        raise BackupError(
            "The backup file is damaged or incomplete (the recovery key is the right one). "
            "Use another copy of it or another backup."
        ) from e


def read_manifest(zip_path: Path, key: BackupKey | None = None) -> dict[str, Any]:
    try:
        with open_archive(zip_path, key) as zf:
            data = json.loads(zf.read(MANIFEST_NAME))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise BackupError("Not a valid SCM backup (manifest.json is missing).") from e
    if not isinstance(data, dict):
        raise BackupError("Not a valid SCM backup (bad manifest).")
    return data


def verify_backup(
    zip_path: Path, typed: Iterable[BackupKey] = (), *, settings: Settings | None = None
) -> dict[str, Any]:
    """Validate a backup without touching live data; returns its manifest. With
    ``settings`` the keys of this server count too, and the database is unpacked for its
    check inside the data directory instead of the system's temporary folder."""
    known = keys.load(settings).keys.values() if settings is not None else ()
    key = find_key(zip_path, typed, known)
    manifest = read_manifest(zip_path, key)
    if int(manifest.get("format_version", 0)) != FORMAT_VERSION:
        raise BackupError("Unsupported backup format version.")
    with open_archive(zip_path, key) as zf:
        if zf.testzip() is not None:
            raise BackupError("Backup archive is corrupted.")
        if DB_NAME not in zf.namelist():
            raise BackupError("Backup does not contain the database.")
        prefix = CHECK_PREFIX if settings is not None else "scm-verify-"
        where = settings.data_dir if settings is not None else None
        with tempfile.TemporaryDirectory(prefix=prefix, dir=where) as tmp:
            _extract(zf, Path(tmp), only_db=True)  # testzip has read the files already
            _integrity_check(Path(tmp) / DB_NAME)
    return manifest


def decrypt_backup(source: Path, target: Path, key: BackupKey, *, settings: Settings) -> None:
    """Write the plain zip of an encrypted backup to ``target``, which must not exist and
    must not be among the backups: there it would be listed, copied to the second disk and
    the cloud, and push an encrypted one out."""
    if target.resolve().is_relative_to(settings.backups_dir.resolve()):
        raise BackupError(
            "The plain file cannot be written into the folder of the backups: "
            "choose another place with --out."
        )
    if target.exists():
        raise BackupError("The target file exists already: choose another name.")
    part = target.with_name(target.name + ".part")
    try:
        with source.open("rb") as fin, part.open("wb") as fout:
            sealed.decrypt_stream(fin, fout, key.secret, SEALED_MAGIC)
        os.replace(part, target)
    except sealed.CryptoError as e:
        raise BackupError("The backup file is damaged or incomplete.") from e
    except OSError as e:
        raise BackupError(f"The file cannot be written ({type(e).__name__}).") from e
    finally:
        with contextlib.suppress(OSError):
            part.unlink()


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


def restore_backup(settings: Settings, zip_path: Path, typed: Iterable[BackupKey] = ()) -> Path:
    """Replace the live database and uploads with the ones from ``zip_path``.

    The previous ``scm.db*`` and ``uploads/`` are moved to
    ``data/restore-previous-<timestamp>/`` (never deleted). The server must be stopped.
    Returns the directory holding the previous data. An encrypted backup opens with a key
    of this server or one of the ``typed`` ones.
    """
    db_path = sqlite_path(settings)
    if not zip_path.is_file():
        raise BackupError("Backup file not found.")
    settings.ensure_dirs()
    with backup_lock(settings):
        given = list(typed)
        verify_backup(zip_path, given, settings=settings)
        key = find_key(zip_path, given, keys.load(settings).keys.values())
        stage = Path(tempfile.mkdtemp(prefix=RESTORE_PREFIX, dir=settings.data_dir))
        previous = settings.data_dir / f"restore-previous-{_utcnow():%Y%m%d-%H%M%S}"
        n = 1
        while previous.exists():
            n += 1
            previous = settings.data_dir / f"restore-previous-{_utcnow():%Y%m%d-%H%M%S}-{n}"
        moved: list[tuple[Path, Path]] = []
        try:
            with open_archive(zip_path, key) as zf:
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
