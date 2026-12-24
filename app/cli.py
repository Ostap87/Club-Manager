"""Command line interface: ``python -m app.cli <command>``.

Commands
  db upgrade [target]                 apply migrations (core + installed modules)
  db revision -m MSG [--module NAME]  autogenerate a migration
  create-club --name NAME [--slug S]  add a club (multi-club is data, not code)
  create-admin                        create an admin user (interactive; no defaults)
  seed-demo                           generate fake demo data (never real data)
  backup create | list                back up data/ now, or list existing backups
  backup restore FILE --yes           restore a backup (stop the server first)
  backup check FILE                   check that a backup is whole and can be opened
  backup decrypt FILE [--out ZIP]     write the plain zip of an encrypted backup
                                      (the recovery key is asked, or --key-file PATH)
  jobs list | run JOB_ID              list module scheduled jobs, or run one now
  reset-2fa --username NAME           switch 2FA off for a locked-out user
  reset-password --username NAME      give a user a temporary password (printed once)
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import re
import secrets
import sys
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import column, insert, inspect, select, table
from sqlalchemy.orm import Session

from app.core import backup, clock, migrate
from app.core.audit.service import actor_for, bind_actor, install_audit_hooks, record
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.auth.passwords import generate_password, hash_password, password_policy_errors
from app.core.auth.service import normalize_username
from app.core.backup import keys as backup_keys
from app.core.backup import mirror
from app.core.config import Settings, get_settings
from app.core.context import Actor
from app.core.db import get_db, init_db, utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club, Role, User, UserClub
from app.core.modules.registry import registry
from app.core.storage import configure_storage


def _session(settings: Settings) -> Session:
    db = init_db(settings.db_url)
    install_audit_hooks()
    configure_storage(settings)
    registry.load(settings.modules)
    session = db.session()
    bind_actor(session, Actor(None, "cli", None, None))
    return session


def slugify(name: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")
    return slug or secrets.token_hex(4)


def _prompt(label: str, value: str | None) -> str:
    while not value:
        value = input(f"{label}: ").strip()
    return value


def _read_stdin_line() -> str:
    """One line from stdin for ``--password-stdin``.

    Read as bytes and decoded as UTF-8 so the console code page (e.g. cp1251) does not
    matter, dropping a UTF-8 byte order mark: Windows PowerShell adds one when piping
    with a UTF-8 ``$OutputEncoding``, and ``Out-File`` writes one in PowerShell 5.1.
    The line ending (LF or CRLF) is removed; any other character is kept, so the
    password policy still rejects leading or trailing spaces.
    """
    buffer = getattr(sys.stdin, "buffer", None)
    line: str
    if buffer is not None:
        try:
            line = buffer.readline().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise SystemExit("Password rejected: stdin is not valid UTF-8") from None
    else:  # already-decoded text stream (e.g. in tests)
        line = sys.stdin.readline().removeprefix("\ufeff")
    return line.removesuffix("\n").removesuffix("\r")


def _read_password(
    settings: Settings, username: str, from_stdin: bool, names: Sequence[str] = ()
) -> str:
    if from_stdin:
        pw = _read_stdin_line()
        errors = password_policy_errors(
            pw, min_length=settings.password_min_length, username=username, names=names
        )
        if errors:
            raise SystemExit(f"Password rejected: {', '.join(errors)}")
        return pw
    while True:
        pw = getpass.getpass("Password: ")
        errors = password_policy_errors(
            pw, min_length=settings.password_min_length, username=username, names=names
        )
        if errors:
            print(
                f"Rejected ({', '.join(errors)}). At least {settings.password_min_length} "
                "characters with an upper-case letter, a lower-case letter and a digit; not a "
                "common word, a name or a run of keys.",
                file=sys.stderr,
            )
            continue
        if getpass.getpass("Repeat password: ") != pw:
            print("Passwords do not match.", file=sys.stderr)
            continue
        return pw


def cmd_create_club(settings: Settings, args: argparse.Namespace) -> None:
    with _session(settings) as db:
        slug = args.slug or slugify(args.name)
        if db.scalar(select(Club).where(Club.slug == slug)):
            raise SystemExit(f"Club with slug {slug!r} already exists")
        club = Club(name=args.name, slug=slug)
        db.add(club)
        db.commit()
        print(f"Created club {club.name!r} ({club.id})")


def cmd_create_admin(settings: Settings, args: argparse.Namespace) -> None:
    with _session(settings) as db:
        clubs = list(db.scalars(select(Club).order_by(Club.created_at)))
        if args.club:
            club = next((c for c in clubs if args.club in (c.slug, c.id)), None)
            if club is None:
                raise SystemExit(f"Unknown club {args.club!r}")
        elif clubs:
            club = clubs[0]
        else:
            name = _prompt("Club name (first run)", args.club_name)
            club = Club(name=name, slug=slugify(name))
            db.add(club)
            db.flush()
            print(f"Created club {name!r}")

        username = normalize_username(_prompt("Username", args.username))
        if db.scalar(select(User).where(User.username == username)):
            raise SystemExit(f"User {username!r} already exists")
        display_name = _prompt("Display name", args.display_name)
        raw_email = getattr(args, "email", None)
        no_email = bool(getattr(args, "no_email", False))
        if raw_email and no_email:
            raise SystemExit("Give either --email or --no-email, not both")
        if not raw_email and not no_email:
            if args.password_stdin:
                # Scripted: stdin is the password, nobody can answer a question.
                raise SystemExit(
                    "--email is required: it is where a password reset link goes "
                    "(--no-email only for test and demo installations)"
                )
            raw_email = _prompt("E-mail (for password recovery)", None)
        try:
            email = normalize_email(raw_email)
        except InvalidEmail as e:
            raise SystemExit(f"Not a single e-mail address: {raw_email!r}") from e
        password = _read_password(
            settings, username, args.password_stdin, names=[club.name, display_name]
        )

        first_admin = db.scalar(select(User.id).where(User.is_superadmin.is_(True))) is None
        user = User(
            username=username,
            display_name=display_name,
            password_hash=hash_password(password),
            email=email,
            is_superadmin=first_admin,
        )
        db.add(user)
        db.flush()
        db.add(UserClub(user_id=user.id, club_id=club.id, role=Role.ADMIN.value))
        db.commit()
        kind = "super-admin" if first_admin else "admin"
        print(f"Created {kind} {username!r} in club {club.name!r}")
        if email is None:
            print(
                "Warning: --no-email. Without an e-mail address (or a linked Telegram) "
                "this admin cannot recover a forgotten password; add one under "
                "My account -> Password."
            )


def cmd_seed_demo(settings: Settings, args: argparse.Namespace) -> None:
    with _session(settings) as db:
        club = db.scalar(select(Club).order_by(Club.created_at))
        if club is None:
            raise SystemExit("No club yet. Run create-admin first.")
        admin = db.scalar(
            select(User)
            .join(UserClub)
            .where(UserClub.club_id == club.id, UserClub.role == Role.ADMIN.value)
        )
        actor = Actor(admin.id if admin else None, "seed", club.id, Role.ADMIN)
        bind_actor(db, actor)
        ctx = clock.club_context(db, club.id, actor)  # the demo data is dated by the club's day
        for i in range(1, 3):
            uname = f"demo.coach{i}"
            if db.scalar(select(User).where(User.username == uname)):
                continue
            pw = generate_password(max(16, settings.password_min_length))
            u = User(
                username=uname,
                display_name=f"Demo Coach {i}",
                password_hash=hash_password(pw),
                must_change_password=True,
            )
            db.add(u)
            db.flush()
            db.add(UserClub(user_id=u.id, club_id=club.id, role=Role.COACH.value))
            print(f"demo coach: {uname} / {pw}")
        db.commit()
        for spec in registry.all():
            if spec.seed:
                spec.seed(db, ctx, args.count)
                db.commit()
        print("Demo data generated.")


def _record_as_stored(db: Session, stored: set[str], name: str, event: str) -> None:
    """The entry of a backup in a log that lacks the newest columns; the migrations that
    add them fill them in."""
    entry = {
        "id": new_id(),
        "actor_name": actor_for(db).display_name,
        "action": "backup",
        "entity_type": "backup",
        "entity_id": name,
        "summary": event,
        "created_at": utcnow(),
    }
    known = AuditLog.__table__.columns
    log = table("audit_log", *(column(k, known[k].type) for k in entry if k in stored))
    db.execute(insert(log).values({k: v for k, v in entry.items() if k in stored}))


def _audit_backup(settings: Settings, event: str, name: str) -> None:
    """Best effort: an audit entry must never turn a good backup/restore into a failure."""
    try:
        with _session(settings) as db:
            stored = {c["name"] for c in inspect(db.connection()).get_columns("audit_log")}
            if stored >= set(AuditLog.__table__.columns.keys()):
                record(db, "backup", "backup", name, summary=event)
            else:  # restored from an older version; ``db upgrade`` comes after
                _record_as_stored(db, stored, name, event)
            db.commit()
    except Exception as e:  # e.g. a restored database from an older schema
        print(f"Note: audit entry not written ({type(e).__name__}).", file=sys.stderr)
    finally:
        # Release the SQLite file (Windows cannot move a file that is still open).
        with contextlib.suppress(RuntimeError):
            get_db().dispose()


def _size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _backup_path(settings: Settings, name: str) -> Path:
    """A path, or a bare file name from ``backup list``."""
    path = Path(name)
    if not path.exists() and backup.get_backup(settings, name):
        path = settings.backups_dir / name
    if not path.is_file():
        raise backup.BackupError("Backup file not found.")
    return path


def _key_from_file(path: str) -> backup_keys.BackupKey:
    """The first line of the file that is a recovery key: the saved file explains itself
    in words around it."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise SystemExit(f"The key file cannot be read ({type(e).__name__}).") from None
    for line in text.splitlines():
        with contextlib.suppress(backup_keys.KeyMistyped):
            return backup_keys.parse_recovery(line)
    raise SystemExit("The key file holds no recovery key: 14 groups of 4 letters and digits.")


def _typed_key(
    settings: Settings, args: argparse.Namespace, path: Path
) -> backup_keys.BackupKey | None:
    """The recovery key for ``path``: from ``--key-file``, or asked without showing it when
    the backup is encrypted with a key this server does not have. Never an argument: those
    stay in the history of the shell and in the list of processes."""
    if args.key_file:
        return _key_from_file(args.key_file)
    number = backup.needed_key(path)
    if number is None:
        return None
    with contextlib.suppress(backup.BackupKeyNeeded):
        backup.find_key(path, known=backup_keys.load(settings).keys.values())
        return None
    print(f"This backup is encrypted with the key number {number}.", file=sys.stderr)
    for _attempt in range(3):
        try:
            return backup_keys.parse_recovery(getpass.getpass("Recovery key (not shown): "))
        except backup_keys.KeyMistyped:
            print(
                "This is not a recovery key: a character is wrong or missing. "
                "It is 14 groups of 4 letters and digits.",
                file=sys.stderr,
            )
    raise SystemExit("No recovery key was given: nothing is changed.")


def _keep_key(settings: Settings, key: backup_keys.BackupKey) -> None:
    """After a restore on another computer: the server learns the key, and when the
    restored club had encryption on with it, goes on encrypting. Best effort."""
    try:
        ring = backup_keys.load(settings)
        with mirror.open_session(settings) as db:
            expected = backup_keys.expected_id(mirror.primary_club(db))
        activate = ring.active is None and expected == key.id
        backup_keys.add(settings, key, activate=activate)
    except Exception as e:  # e.g. an older schema: the page asks for the key later
        print(f"Note: the key was not kept on this server ({type(e).__name__}).", file=sys.stderr)
        return
    if activate:
        print("New backups are encrypted with the same recovery key.")


def cmd_backup(settings: Settings, args: argparse.Namespace) -> None:
    try:
        if args.backup_cmd == "create":
            # The modules' "backup.created" hooks (e.g. the cloud copy) must run here too.
            registry.load(settings.modules)
            info = backup.create_backup(settings)
            _audit_backup(settings, "created", info.name)
            print(f"Created {info.path} ({_size(info.size)}, {info.duration_seconds} s)")
            if backup.get_health(settings).note == "clock":
                print(
                    "Warning: this backup is dated before older ones. It is kept, but the "
                    "clock of the computer looks wrong: check its date and time.",
                    file=sys.stderr,
                )
        elif args.backup_cmd == "list":
            items = backup.list_backups(settings)
            if not items:
                print(f"No backups in {settings.backups_dir}")
            for b in items:
                number = backup.needed_key(b.path)
                note = f"  encrypted, key {number}" if number else ""
                if backup.is_damaged(b.path):
                    note = "  DAMAGED"
                print(f"{b.created_at:%Y-%m-%d %H:%M:%S} UTC  {_size(b.size):>10}  {b.name}{note}")
        elif args.backup_cmd == "restore":
            if not args.yes:
                raise SystemExit(
                    "Restore replaces the live database and uploads.\n"
                    "1. Stop the server first (e.g. `docker compose stop app`): a "
                    "database that is in use is not replaced.\n"
                    "2. Run again with --yes to confirm.\n"
                    "The current data is kept in data/restore-previous-<timestamp>/."
                )
            path = _backup_path(settings, args.zip)
            key = _typed_key(settings, args, path)
            # The migrations of every module switched on count as known to this program.
            registry.load(settings.modules)
            previous = backup.restore_backup(settings, path, [key] if key else [])
            if key is not None and backup.needed_key(path) is not None:
                _keep_key(settings, key)
            _audit_backup(settings, "restored", path.name)
            print(f"Restored {path.name}. Previous data kept in {previous}.")
            print("Next: run `python -m app.cli db upgrade`, then start the server.")
        elif args.backup_cmd == "check":
            path = _backup_path(settings, args.zip)
            key = _typed_key(settings, args, path)
            settings.ensure_dirs()
            registry.load(settings.modules)
            manifest = backup.verify_backup(path, [key] if key else [], settings=settings)
            kind = "encrypted" if backup.needed_key(path) else "not encrypted"
            print(
                f"{path.name} is whole ({kind}): made {manifest.get('created_at')} by version "
                f"{manifest.get('app_version')}, {manifest.get('file_count')} files."
            )
        elif args.backup_cmd == "decrypt":
            path = _backup_path(settings, args.zip)
            if backup.is_damaged(path):
                raise backup.BackupDamaged
            if backup.needed_key(path) is None:
                raise SystemExit("This backup is not encrypted: use it as it is.")
            typed = _typed_key(settings, args, path)
            key = backup.find_key(
                path, [typed] if typed else [], backup_keys.load(settings).keys.values()
            )
            assert key is not None
            out = Path(args.out) if args.out else Path(f"{path.stem}.plain.zip")
            backup.decrypt_backup(path, out, key, settings=settings)
            print(f"Written {out.resolve()}.")
            print("It is NOT encrypted: delete it when you no longer need it.")
    except backup.BackupError as e:
        raise SystemExit(f"Error: {e}") from e


# ---- jobs (module scheduled jobs, see app.core.jobs) -------------------------------------


def _add_jobs_parser(sub: Any) -> None:
    jb = sub.add_parser("jobs").add_subparsers(dest="jobs_cmd", required=True)
    jb.add_parser("list", help="list the scheduled jobs of the installed modules")
    jr = jb.add_parser("run", help="run one job now (e.g. from cron)")
    jr.add_argument("job_id")


def cmd_jobs(settings: Settings, args: argparse.Namespace) -> None:
    from app.core import i18n, jobs
    from app.core.events.bus import bus

    init_db(settings.db_url)
    install_audit_hooks()
    configure_storage(settings)
    bus.clear()
    registry.load(settings.modules)
    i18n.setup([settings.default_locale], [m.locale_dir for m in registry.all() if m.locale_dir])
    if args.jobs_cmd == "list":
        items = jobs.collect_jobs(registry)
        if not items:
            print("No scheduled jobs (no installed module contributes one).")
        for j in items:
            cron = " ".join(f"{k}={v}" for k, v in j.cron.items())
            print(f"{j.id:<32} {cron:<24} {j.description}")
        return
    job = jobs.find_job(registry, args.job_id)
    if job is None:
        raise SystemExit(f"Unknown job {args.job_id!r}. See `python -m app.cli jobs list`.")
    for spec in registry.all():  # event subscribers, as in the app lifespan
        if spec.on_startup:
            spec.on_startup()
    if not jobs.run_job(settings, job, manual=True):
        raise SystemExit(f"Job {job.id} did not complete (locked or failed); see the log.")
    print(f"Job {job.id} done.")


# ---- reset-2fa (locked-out user, e.g. the only super-admin) --------------------------------


def _add_reset_2fa_parser(sub: Any) -> None:
    r2 = sub.add_parser("reset-2fa", help="switch 2FA off for a user who lost the phone")
    r2.add_argument("--username", required=True)


def _address_lines(db: Any, settings: Settings, user: User, restored: Any) -> str:
    """After a reset on the computer: the address the account has now, and whether the
    reset put it (or a linked chat) back, so the new password is told to its owner. The
    letters about an address that went back are sent here."""
    from app.core.auth.reset import restored_letters, send_letters

    lines = [f"Address of the account now: {restored.email or 'none'}."]
    if restored.address_back:
        lines.append(
            "It was put back: the address had been changed from a new device that nobody"
            " vouched for. Both addresses are told."
        )
    if restored.channels:
        lines.append("Put back as well, for the same reason: " + ", ".join(restored.channels) + ".")
    letters = restored_letters(db, settings, user, restored)
    if letters:
        send_letters(letters, settings)
    return "\n".join(lines)


def cmd_reset_2fa(settings: Settings, args: argparse.Namespace) -> None:
    from app.core.auth.twofactor import TwoFactorService

    with _session(settings) as db:
        user = db.scalar(
            select(User).where(
                User.username == normalize_username(args.username), User.deleted_at.is_(None)
            )
        )
        if user is None:
            raise SystemExit(f"No user {args.username!r}.")
        was_enabled = user.totp_enabled
        svc = TwoFactorService(db, settings)
        svc.reset_by_cli(user)
        told = _address_lines(db, settings, user, svc.restored)
    print(
        f"2FA reset for {user.username}. They can sign in with the password and set it up again."
        if was_enabled
        else f"{user.username} had no 2FA; cleared any unfinished setup."
    )
    print(told)


# ---- reset-password (lost password, no mail; e.g. the only super-admin) --------------------


def _add_reset_password_parser(sub: Any) -> None:
    rp = sub.add_parser(
        "reset-password", help="set a temporary password for a user who lost theirs"
    )
    rp.add_argument("--username", required=True)


def cmd_reset_password(settings: Settings, args: argparse.Namespace) -> None:
    from app.core.auth.account_lock import hold_account
    from app.core.auth.service import AuthService

    with _session(settings) as db:
        user = db.scalar(
            select(User).where(
                User.username == normalize_username(args.username), User.deleted_at.is_(None)
            )
        )
        if user is None:
            raise SystemExit(f"No user {args.username!r}.")
        password = generate_password()
        hashed = hash_password(password)  # slow: before the account is held
        hold_account(db, user)  # one change of the sign-in data at a time
        user.password_hash = hashed
        user.must_change_password = True
        auth = AuthService(db, settings)
        auth.revoke_all(user.id)
        auth.cancel_resets(user.id)
        # A letter «Це не я» from before must not shut the password just given.
        restored = auth.forget_answers(user)
        auth.clear_lockout(user.username)  # the locked-out administrator can sign in now
        club_id = user.memberships[0].club_id if user.memberships else None
        record(db, "password_reset", "user", user.id, summary="cli", club_id=club_id)
        db.commit()
        username = user.username
        told = _address_lines(db, settings, user, restored)
    print(f"Temporary password for {username} (shown once, they must change it):")
    print(password)
    print(told)


def main(argv: list[str] | None = None) -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)

    db = sub.add_parser("db").add_subparsers(dest="db_cmd", required=True)
    up = db.add_parser("upgrade")
    up.add_argument("target", nargs="?", default="heads")
    rev = db.add_parser("revision")
    rev.add_argument("-m", "--message", required=True)
    rev.add_argument("--module")

    cc = sub.add_parser("create-club")
    cc.add_argument("--name", required=True)
    cc.add_argument("--slug")

    ca = sub.add_parser("create-admin")
    ca.add_argument("--username")
    ca.add_argument("--display-name")
    ca.add_argument("--email", help="e-mail for password recovery (required)")
    ca.add_argument(
        "--no-email",
        action="store_true",
        help="no e-mail (test and demo installations only: no password recovery)",
    )
    ca.add_argument("--club", help="club slug or id (default: first club)")
    ca.add_argument("--club-name", help="name of the club to create on first run")
    ca.add_argument("--password-stdin", action="store_true", help="read password from stdin")

    sd = sub.add_parser("seed-demo")
    sd.add_argument("--count", type=int, default=40)

    bk = sub.add_parser("backup").add_subparsers(dest="backup_cmd", required=True)
    bk.add_parser("create", help="back up the database and uploads now")
    bk.add_parser("list", help="list backups, newest first")
    br = bk.add_parser("restore", help="restore a backup (the server must be stopped)")
    bc = bk.add_parser("check", help="check that a backup is whole and can be opened")
    bd = bk.add_parser("decrypt", help="write the plain zip of an encrypted backup")
    bd.add_argument(
        "--out", help="default: NAME.plain.zip in the current folder; never among the backups"
    )
    for one in (br, bc, bd):
        one.add_argument("zip", metavar="FILE", help="a path, or a name from `backup list`")
        one.add_argument(
            "--key-file",
            metavar="PATH",
            help="a text file with the recovery key (default: it is asked and not shown)",
        )
    br.add_argument("--yes", action="store_true", help="confirm: the server is stopped")
    _add_jobs_parser(sub)
    _add_reset_2fa_parser(sub)
    _add_reset_password_parser(sub)

    args = parser.parse_args(argv)
    if args.cmd == "db":
        if args.db_cmd == "upgrade":
            migrate.upgrade(settings, args.target)
        else:
            migrate.revision(settings, args.message, module=args.module)
    elif args.cmd == "create-club":
        cmd_create_club(settings, args)
    elif args.cmd == "create-admin":
        cmd_create_admin(settings, args)
    elif args.cmd == "seed-demo":
        cmd_seed_demo(settings, args)
    elif args.cmd == "backup":
        cmd_backup(settings, args)
    elif args.cmd == "jobs":
        cmd_jobs(settings, args)
    elif args.cmd == "reset-2fa":
        cmd_reset_2fa(settings, args)
    elif args.cmd == "reset-password":
        cmd_reset_password(settings, args)


if __name__ == "__main__":
    main()
