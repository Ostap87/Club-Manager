"""First-run setup: register the first club and its manager from the browser.

While the installation has no users, every web page redirects to ``/setup``. The form
is protected by a one-time setup code written to ``<data_dir>/setup-code`` and to the
server log, so somebody who merely reaches the port cannot claim the installation.
Once the first user exists the page returns 404 and the code file is removed.

Five wrong codes in a row lock the form for fifteen minutes and replace the code (the new
one is in the same file and in the server log): the code is short enough to be guessed
by someone allowed to try without end. The count is kept in ``<data_dir>/setup-attempts``
so a restart does not reset it.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.admin.service import USERNAME_ALLOWED
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.auth.passwords import hash_password, password_policy_errors
from app.core.auth.service import normalize_username
from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.core.models import Club, Role, User, UserClub

log = logging.getLogger(__name__)

CODE_FILE = "setup-code"
ATTEMPTS_FILE = "setup-attempts"
# Wrong codes in a row before the form is locked, and for how long.
MAX_CODE_ATTEMPTS = 5
CODE_LOCK = timedelta(minutes=15)
LOCALE_DIR = Path(__file__).resolve().parent / "locale"
# Database URLs known to have users; setup is never needed again for them.
_done: set[str] = set()


class SetupDone(Exception):
    """The installation already has its users (and its super-administrator): the first
    run is over, nobody may claim it again."""


def _key(db: Session) -> str:
    return str(db.get_bind().engine.url)


def needs_setup(db: Session) -> bool:
    """True until the first user exists. Cached once False."""
    key = _key(db)
    if key in _done:
        return False
    if db.scalar(select(User.id).limit(1)) is not None:
        _done.add(key)
        return False
    return True


def needs_setup_now() -> bool:
    """``needs_setup`` with a short-lived session of its own (middleware, startup)."""
    db = get_db().session()
    try:
        return needs_setup(db)
    finally:
        db.close()


def _code_path(settings: Settings) -> Path:
    return settings.data_dir / CODE_FILE


def ensure_code(settings: Settings) -> str:
    """Return the current setup code, creating (and logging) it when missing."""
    path = _code_path(settings)
    if path.exists():
        code = path.read_text(encoding="utf-8").strip()
        if code:
            return code
    code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(code + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    log.warning(
        "First run: open /setup in the browser and enter the setup code %s (also in %s)",
        code,
        path,
    )
    return code


def check_code(settings: Settings, given: str) -> bool:
    path = _code_path(settings)
    if not path.exists():
        return False
    expected = path.read_text(encoding="utf-8").strip().upper()
    return bool(expected) and hmac.compare_digest(expected.encode(), given.strip().upper().encode())


def discard_code(settings: Settings) -> None:
    _code_path(settings).unlink(missing_ok=True)
    _attempts_path(settings).unlink(missing_ok=True)


def _attempts_path(settings: Settings) -> Path:
    return settings.data_dir / ATTEMPTS_FILE


def _read_attempts(settings: Settings) -> tuple[int, datetime | None]:
    """(wrong codes in a row, end of the lock or None); a damaged file counts as none."""
    try:
        raw = json.loads(_attempts_path(settings).read_text(encoding="utf-8"))
        failures = int(raw.get("failures", 0))
        until = datetime.fromisoformat(raw["locked_until"]) if raw.get("locked_until") else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return 0, None
    return max(failures, 0), until


def _write_attempts(settings: Settings, failures: int, until: datetime | None) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    body = {"failures": failures, "locked_until": until.isoformat() if until else None}
    _attempts_path(settings).write_text(json.dumps(body), encoding="utf-8")


def locked_until(settings: Settings, now: datetime | None = None) -> datetime | None:
    """When the lock after too many wrong codes ends; None while the form is open."""
    _failures, until = _read_attempts(settings)
    return until if until is not None and until > (now or utcnow()) else None


def code_accepted(settings: Settings, given: str, now: datetime | None = None) -> str | None:
    """Check the code and count it. Returns None when it is right, else the i18n key of
    the error: a wrong code, or the lock (the fifth wrong code in a row starts it and
    replaces the code; while it lasts no code is checked)."""
    now = now or utcnow()
    if locked_until(settings, now) is not None:
        return "setup.error.locked"
    if check_code(settings, given):
        _attempts_path(settings).unlink(missing_ok=True)
        return None
    failures, _until = _read_attempts(settings)
    failures += 1
    if failures < MAX_CODE_ATTEMPTS:
        _write_attempts(settings, failures, None)
        return "setup.error.code"
    _write_attempts(settings, 0, now + CODE_LOCK)
    _code_path(settings).unlink(missing_ok=True)
    log.warning("Setup: %s wrong setup codes in a row; the form is locked", MAX_CODE_ATTEMPTS)
    ensure_code(settings)
    return "setup.error.locked"


def _slugify(name: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")
    return slug or "club-" + secrets.token_hex(3)


@dataclass
class SetupForm:
    code: str = ""
    club_name: str = ""
    display_name: str = ""
    username: str = ""
    email: str = ""
    password: str = ""
    password2: str = ""


def validate(settings: Settings, form: SetupForm) -> dict[str, str]:
    errors: dict[str, str] = {}
    code_error = code_accepted(settings, form.code)
    if code_error:
        errors["code"] = code_error
    if not form.club_name.strip() or len(form.club_name.strip()) > 200:
        errors["club_name"] = "setup.error.club_name"
    if not form.display_name.strip() or len(form.display_name.strip()) > 200:
        errors["display_name"] = "setup.error.display_name"
    username = normalize_username(form.username)
    if not 3 <= len(username) <= 64 or not set(username) <= USERNAME_ALLOWED:
        errors["username"] = "admin.users.error.username_format"
    # The manager's e-mail is required: it is the minimum channel a password reset
    # link goes to (Telegram can be added later).
    try:
        if normalize_email(form.email) is None:
            errors["email"] = "setup.error.email"
    except InvalidEmail:
        errors["email"] = "auth.email.invalid"
    policy = password_policy_errors(
        form.password,
        min_length=settings.password_min_length,
        username=username,
        names=[form.club_name, form.display_name],
    )
    if policy:
        errors["password"] = policy[0]
    elif form.password != form.password2:
        errors["password2"] = "setup.error.password_mismatch"
    return errors


def create_club_and_manager(db: Session, form: SetupForm) -> tuple[Club, User]:
    """Create the club and its manager: an admin of the club and the installation owner,
    the only super-administrator. Raises ``SetupDone`` once any user exists (a second
    request racing the first, a stale page): there is exactly one super-administrator,
    and the database refuses a second one too (``uq_user_single_superadmin``)."""
    if db.scalar(select(User.id).limit(1)) is not None:
        raise SetupDone
    name = form.club_name.strip()
    # A club may already exist (created with the CLI ``create-club``): adopt it.
    club = db.scalar(select(Club).order_by(Club.created_at).limit(1))
    if club is None:
        club = Club(name=name, slug=_slugify(name))
        db.add(club)
    else:
        club.name = name
    db.flush()
    user = User(
        username=normalize_username(form.username),
        display_name=form.display_name.strip(),
        password_hash=hash_password(form.password),
        email=normalize_email(form.email),
        is_superadmin=True,
    )
    db.add(user)
    db.flush()
    db.add(UserClub(user_id=user.id, club_id=club.id, role=Role.ADMIN.value))
    return club, user
