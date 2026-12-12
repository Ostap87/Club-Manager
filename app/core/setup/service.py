"""First-run setup: register the first club and its manager from the browser.

While the installation has no users, every web page redirects to ``/setup``. The form
is protected by a one-time setup code written to ``<data_dir>/setup-code`` and to the
server log, so somebody who merely reaches the port cannot claim the installation.
Once the first user exists the page returns 404 and the code file is removed.
"""

from __future__ import annotations

import contextlib
import hmac
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.admin.service import USERNAME_ALLOWED
from app.core.auth.passwords import hash_password, password_policy_errors
from app.core.auth.service import normalize_username
from app.core.config import Settings
from app.core.db import get_db
from app.core.models import Club, Role, User, UserClub

log = logging.getLogger(__name__)

CODE_FILE = "setup-code"
LOCALE_DIR = Path(__file__).resolve().parent / "locale"
# Database URLs known to have users; setup is never needed again for them.
_done: set[str] = set()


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


def reset_cache() -> None:
    _done.clear()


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
    password: str = ""
    password2: str = ""


def validate(settings: Settings, form: SetupForm) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not check_code(settings, form.code):
        errors["code"] = "setup.error.code"
    if not form.club_name.strip() or len(form.club_name.strip()) > 200:
        errors["club_name"] = "setup.error.club_name"
    if not form.display_name.strip() or len(form.display_name.strip()) > 200:
        errors["display_name"] = "setup.error.display_name"
    username = normalize_username(form.username)
    if not 3 <= len(username) <= 64 or not set(username) <= USERNAME_ALLOWED:
        errors["username"] = "admin.users.error.username_format"
    policy = password_policy_errors(
        form.password, min_length=settings.password_min_length, username=username
    )
    if policy:
        errors["password"] = policy[0]
    elif form.password != form.password2:
        errors["password2"] = "setup.error.password_mismatch"
    return errors


def create_club_and_manager(db: Session, form: SetupForm) -> tuple[Club, User]:
    """Create the club and its manager: an admin of the club and the installation owner."""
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
        is_superadmin=True,
    )
    db.add(user)
    db.flush()
    db.add(UserClub(user_id=user.id, club_id=club.id, role=Role.ADMIN.value))
    return club, user
