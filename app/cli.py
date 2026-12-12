"""Command line interface: ``python -m app.cli <command>``.

Commands
  db upgrade [target]                 apply migrations (core + installed modules)
  db revision -m MSG [--module NAME]  autogenerate a migration
  create-club --name NAME [--slug S]  add a club (multi-club is data, not code)
  create-admin                        create an admin user (interactive; no defaults)
  seed-demo                           generate fake demo data (never real data)
"""

from __future__ import annotations

import argparse
import getpass
import re
import secrets
import sys
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.audit.service import bind_actor, install_audit_hooks
from app.core.auth.passwords import hash_password, password_policy_errors
from app.core.auth.service import normalize_username
from app.core.config import Settings, get_settings
from app.core.context import Actor, ClubContext
from app.core.db import init_db
from app.core.models import Club, Role, User, UserClub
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


def _read_password(settings: Settings, username: str, from_stdin: bool) -> str:
    if from_stdin:
        pw = _read_stdin_line()
        errors = password_policy_errors(
            pw, min_length=settings.password_min_length, username=username
        )
        if errors:
            raise SystemExit(f"Password rejected: {', '.join(errors)}")
        return pw
    while True:
        pw = getpass.getpass("Password: ")
        errors = password_policy_errors(
            pw, min_length=settings.password_min_length, username=username
        )
        if errors:
            print(
                f"Rejected ({', '.join(errors)}). Minimum length: {settings.password_min_length}.",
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
        password = _read_password(settings, username, args.password_stdin)

        first_admin = db.scalar(select(User.id).where(User.is_superadmin.is_(True))) is None
        user = User(
            username=username,
            display_name=display_name,
            password_hash=hash_password(password),
            is_superadmin=first_admin,
        )
        db.add(user)
        db.flush()
        db.add(UserClub(user_id=user.id, club_id=club.id, role=Role.ADMIN.value))
        db.commit()
        kind = "super-admin" if first_admin else "admin"
        print(f"Created {kind} {username!r} in club {club.name!r}")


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
        ctx = ClubContext(club_id=club.id, actor=actor)
        for i in range(1, 3):
            uname = f"demo.coach{i}"
            if db.scalar(select(User).where(User.username == uname)):
                continue
            pw = secrets.token_urlsafe(12)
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
    ca.add_argument("--club", help="club slug or id (default: first club)")
    ca.add_argument("--club-name", help="name of the club to create on first run")
    ca.add_argument("--password-stdin", action="store_true", help="read password from stdin")

    sd = sub.add_parser("seed-demo")
    sd.add_argument("--count", type=int, default=40)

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


if __name__ == "__main__":
    main()
