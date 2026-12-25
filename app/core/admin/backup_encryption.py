"""Encryption of the local backups: the page ``/admin/backups/encryption`` and its API.

Turning it on takes three steps, so that nobody ends up with backups that cannot be opened:
the page makes a recovery key and shows it once; the person saves it outside the server; and
types its last group back without the key on the screen. Until then backups are plain. The
key is only in the answer to a POST (never in an address, a GET page or a cache), and the
change log says that it was shown, not what it is.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core import backup
from app.core.admin.backups import SuperAdminActor
from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import DbSession, SettingsDep
from app.core.backup import keys, mirror
from app.core.backup.keys import BackupKey
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(prefix="/backups/encryption", include_in_schema=False)
api = APIRouter(prefix="/backups/encryption", tags=["admin"])

PAGE = "/admin/backups/encryption"
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
ANSWER_MAX = 200
# The fields with a key end in ``_secret``: the page that asks for the password again without
# scripts does not write such a field into itself (``app.core.auth.confirm_router``).
NUMBER_MAX = 20


def summary(db: Session, settings: Settings) -> dict[str, Any]:
    """What the page says, without any key: the state, the keys by number and how many of
    the stored backups need each of them."""
    ring = keys.load(settings)
    club = mirror.primary_club(db)
    needed: dict[str | None, int] = {}
    damaged: list[str] = []
    for info in backup.list_backups(settings):
        if backup.is_damaged(info.path):
            damaged.append(info.name)
            continue
        number = backup.needed_key(info.path)
        needed[number] = needed.get(number, 0) + 1
    active = ring.active
    expected = keys.expected_id(club)
    return {
        "state": keys.state(ring, club),
        "active": active,
        "pending": ring.pending is not None,
        "expected": keys.key_number(expected) if expected else None,
        # The key that is missing in use is in the file of this server: no need to type it.
        "here": active is None and expected is not None and _held(ring, expected),
        "supported": backup.is_supported(settings),
        "damaged": damaged,
        "plain": needed.pop(None, 0),
        "sealed": sum(needed.values()),
        # Older keys that stored backups still need, also ones this server does not have.
        "older": [
            {"number": n, "backups": count, "known": any(k.number == n for k in ring.keys.values())}
            for n, count in sorted(needed.items(), key=lambda i: i[0] or "")
            if active is None or n != active.number
        ],
        "mirror": mirror.choice(club).folder is not None,
        "retention": settings.backup_retention_count,
    }


def _held(ring: keys.KeyRing, key_id: str) -> bool:
    return key_id in ring.keys and key_id != ring.pending_id


def _audit(db: Session, event: str) -> None:
    record(db, "backup", "backup", None, summary=event)


# ---- what is done, the same for the page and the API ----------------------------------------


def _start(db: Session, settings: Settings) -> BackupKey:
    if not backup.is_supported(settings):
        raise ValidationFailed({"database": "backup.enc.unsupported"})
    key = keys.start(settings)
    _audit(db, "encryption_key_shown")
    db.commit()
    return key


def _confirm(db: Session, settings: Settings, answer: str) -> BackupKey:
    before = keys.load(settings).active
    key = keys.confirm(settings, answer)
    if key is None:
        raise ValidationFailed({"answer": "backup.enc.error.answer"})
    keys.remember(db, key)
    _audit(db, "encryption_on" if before is None else "encryption_key_changed")
    db.commit()
    return key


def _show(db: Session, settings: Settings, number: str = "") -> BackupKey | None:
    """The key in use, or by its ``number`` another one that stored backups still need."""
    ring = keys.load(settings)
    key = ring.active
    if number and (key is None or key.number != number):
        stored = {backup.needed_key(info.path) for info in backup.list_backups(settings)}
        key = next((k for k in ring.keys.values() if k.number == number and number in stored), None)
    if key is not None:
        _audit(db, "encryption_key_shown")
        db.commit()
    return key


def _adopt(db: Session, settings: Settings, text: str) -> None:
    """The recovery key typed on a server that has lost it: encryption goes on with it."""
    try:
        key = keys.parse_recovery(text)
    except keys.KeyMistyped as e:
        raise ValidationFailed({"key": "backup.enc.error.typo"}) from e
    expected = keys.expected_id(mirror.primary_club(db))
    if expected is None or keys.load(settings).active is not None:
        raise ValidationFailed({"key": "backup.enc.error.not_waiting"})
    if key.id != expected:
        raise ValidationFailed({"key": "backup.enc.error.other_key"})
    keys.add(settings, key, activate=True)
    _audit(db, "encryption_key_typed")
    db.commit()


def _resume(db: Session, settings: Settings) -> None:
    """Go on with the key that is on this server though not in use: a restored database
    says that encryption is on, and here it was turned off since."""
    expected = keys.expected_id(mirror.primary_club(db))
    if (
        expected is None
        or keys.load(settings).active is not None
        or keys.resume(settings, expected) is None
    ):
        raise ValidationFailed({"key": "backup.enc.error.not_waiting"})
    _audit(db, "encryption_on")
    db.commit()


def _off(db: Session, settings: Settings) -> None:
    on = keys.state(keys.load(settings), mirror.primary_club(db)) in (keys.ON, keys.MISSING)
    keys.turn_off(settings)
    keys.remember(db, None)
    if on:
        _audit(db, "encryption_off")
    db.commit()


# ---- web ------------------------------------------------------------------------------------


def _page(
    page: Any,
    db: Session,
    settings: Settings,
    *,
    shown: BackupKey | None = None,
    new: bool = False,
    errors: dict[str, str] | None = None,
) -> Response:
    response: Response = page.render(
        "core/admin/backup_encryption.html",
        status_code=422 if errors else 200,
        e=summary(db, settings),
        shown=keys.recovery_text(shown) if shown else None,
        shown_number=shown.number if shown else None,
        shown_new=new,
        errors=errors or {},
        tab="backups",
    )
    response.headers.update(PRIVATE)
    return response


@web.get("")
def encryption_page(
    page: PageDep, db: DbSession, settings: SettingsDep, actor: SuperAdminActor
) -> Response:
    return _page(page, db, settings)


@web.post("/start")
def encryption_start(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> Response:
    """Make the recovery key (or show the one that waits to be confirmed)."""
    try:
        key = _start(db, settings)
    except ValidationFailed as e:
        return _page(page, db, settings, errors=e.errors)
    return _page(page, db, settings, shown=key, new=True)


@web.post("/confirm")
def encryption_confirm(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    answer: Annotated[str, Form(alias="answer_secret", max_length=ANSWER_MAX)] = "",
) -> Response:
    try:
        _confirm(db, settings, answer)
    except ValidationFailed as e:
        return _page(page, db, settings, errors=e.errors)
    return redirect(PAGE, flash=("success", "backup.enc.flash.on"))


@web.post("/cancel")
def encryption_cancel(settings: SettingsDep, actor: SuperAdminActor) -> Response:
    keys.cancel(settings)
    return redirect(PAGE, flash=("info", "backup.enc.flash.cancelled"))


@web.post("/key")
def encryption_key(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    number: Annotated[str, Form(max_length=NUMBER_MAX)] = "",
) -> Response:
    """The key in use once more, for a person who lost the note while the server works;
    with ``number`` an older one that stored backups still need."""
    key = _show(db, settings, number)
    if key is None:
        return redirect(PAGE)
    return _page(page, db, settings, shown=key)


@web.post("/adopt")
def encryption_adopt(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    key: Annotated[str, Form(alias="key_secret", max_length=ANSWER_MAX)] = "",
) -> Response:
    try:
        _adopt(db, settings, key)
    except ValidationFailed as e:
        return _page(page, db, settings, errors=e.errors)
    return redirect(PAGE, flash=("success", "backup.enc.flash.on"))


@web.post("/resume")
def encryption_resume(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> Response:
    try:
        _resume(db, settings)
    except ValidationFailed as e:
        return _page(page, db, settings, errors=e.errors)
    return redirect(PAGE, flash=("success", "backup.enc.flash.on"))


@web.post("/off")
def encryption_off(
    db: DbSession, settings: SettingsDep, actor: SuperAdminActor, _confirmed: Confirmed
) -> Response:
    _off(db, settings)
    return redirect(PAGE, flash=("success", "backup.enc.flash.off"))


# ---- API ------------------------------------------------------------------------------------


class OlderKeyOut(BaseModel):
    number: str
    backups: int
    known: bool = Field(description="this server still has the key")


class EncryptionOut(BaseModel):
    """``state``: ``off``; ``pending`` (a key waits to be confirmed, backups are plain);
    ``on``; ``missing`` (it was on, but no key is in use here: backups are plain; with
    ``expected_key_here`` the key is on this server, and ``/resume`` goes on with it)."""

    state: str
    key_number: str | None
    key_created_at: datetime | None
    pending: bool
    expected_key_number: str | None
    expected_key_here: bool
    supported: bool = Field(description="false: this database has no built-in backups")
    plain_backups: int
    encrypted_backups: int
    older_keys: list[OlderKeyOut]
    damaged_backups: list[str] = Field(description="named as encrypted, but no key opens them")


class RecoveryKeyOut(BaseModel):
    key_number: str
    recovery_key: str


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(max_length=ANSWER_MAX, description="the key, or its last group")


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key_number: str = Field(default="", max_length=NUMBER_MAX, description="empty: the one in use")


class AdoptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recovery_key: str = Field(max_length=ANSWER_MAX)


def _out(db: Session, settings: Settings) -> EncryptionOut:
    s = summary(db, settings)
    active: BackupKey | None = s["active"]
    return EncryptionOut(
        state=s["state"],
        key_number=active.number if active else None,
        key_created_at=active.created_at if active else None,
        pending=s["pending"],
        expected_key_number=s["expected"],
        expected_key_here=s["here"],
        supported=s["supported"],
        plain_backups=s["plain"],
        encrypted_backups=s["sealed"],
        older_keys=[OlderKeyOut(**k) for k in s["older"]],
        damaged_backups=s["damaged"],
    )


def _key_out(response: Response, key: BackupKey) -> RecoveryKeyOut:
    response.headers.update(PRIVATE)
    return RecoveryKeyOut(key_number=key.number, recovery_key=keys.recovery_text(key))


@api.get("", response_model=EncryptionOut)
def api_encryption(db: DbSession, settings: SettingsDep, actor: SuperAdminActor) -> EncryptionOut:
    return _out(db, settings)


@api.post("/start", response_model=RecoveryKeyOut, responses={422: {}})
def api_encryption_start(
    response: Response,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> RecoveryKeyOut:
    """Make a recovery key, to turn encryption on or to change the key. Nothing is
    encrypted with it before ``/confirm``; asked again, it returns the waiting key."""
    try:
        return _key_out(response, _start(db, settings))
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e


@api.post("/confirm", response_model=EncryptionOut, responses={422: {}})
def api_encryption_confirm(
    body: ConfirmIn,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> EncryptionOut:
    """Prove that the key was saved: send it, or its last group, back."""
    try:
        _confirm(db, settings, body.answer)
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e
    return _out(db, settings)


@api.delete("/pending", status_code=204)
def api_encryption_cancel(settings: SettingsDep, actor: SuperAdminActor) -> Response:
    """Forget the key that waits to be confirmed."""
    keys.cancel(settings)
    return Response(status_code=204)


@api.post("/key", response_model=RecoveryKeyOut, responses={404: {}})
def api_encryption_key(
    response: Response,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    body: KeyIn | None = None,
) -> RecoveryKeyOut:
    """The key in use, or by its number an older one that stored backups still need.
    404: there is no such key on this server, or nothing needs it."""
    key = _show(db, settings, body.key_number if body else "")
    if key is None:
        raise HTTPException(404)
    return _key_out(response, key)


@api.post("/adopt", response_model=EncryptionOut, responses={422: {}})
def api_encryption_adopt(
    body: AdoptIn,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> EncryptionOut:
    """Give a server that has lost the key (state ``missing``) the saved one."""
    try:
        _adopt(db, settings, body.recovery_key)
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e
    return _out(db, settings)


@api.post("/resume", response_model=EncryptionOut, responses={422: {}})
def api_encryption_resume(
    db: DbSession, settings: SettingsDep, actor: SuperAdminActor, _confirmed: Confirmed
) -> EncryptionOut:
    """Go on with the key that is on this server (``missing`` with ``expected_key_here``)."""
    try:
        _resume(db, settings)
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e
    return _out(db, settings)


@api.delete("", response_model=EncryptionOut)
def api_encryption_off(
    db: DbSession, settings: SettingsDep, actor: SuperAdminActor, _confirmed: Confirmed
) -> EncryptionOut:
    """New backups are plain again; the encrypted ones stay and open with their key."""
    _off(db, settings)
    return _out(db, settings)
