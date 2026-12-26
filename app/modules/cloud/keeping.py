"""Whether the key of the encrypted cloud copies is kept outside this server.

The key is derived from ``.secret_key`` (or is ``SCM_CLOUD_ENCRYPTION_KEY``), so without a
note of it nobody opens the copies after this disk is lost. The super-administrator sees it
on ``/admin/cloud/key`` in the form of the recovery key of the backups
(``app.core.backup.keys``) and types its last group back. The settings of the
installation's first club then remember the id of that key, which says nothing about the key:
another key asks again. The change log says that the key was shown or saved, not what it is.

**When it is needed** (:attr:`Keeping.need`, the row on «Потребує уваги»). ``backups``: plain
backups go to the cloud, encrypted with this key on the way. ``copies``: there are copies made
with it (files of the sections, older backups). Neither, once backups go to the cloud sealed
with the owner's own recovery key: such a backup has the database and all the files in it, so
everything comes back without this key. The older copies still open with this key alone, and
the page says how many there are.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, exists, func, not_, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.backup import is_supported, keys, mirror
from app.core.backup.keys import BackupKey
from app.core.backup.service import SEALED_SUFFIX
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess
from app.modules.cloud import crypto
from app.modules.cloud.areas import BACKUPS
from app.modules.cloud.models import (
    REMOTE_MISSING,
    AccountStatus,
    BackupMode,
    CloudAccount,
    CloudObject,
    CloudSettings,
    ObjectStatus,
)
from app.modules.cloud.service import MODULE, files_key

PAGE = "/admin/cloud/key"
SETTINGS_KEY = "cloud_key"  # in Club.settings


@dataclass(frozen=True)
class Keeping:
    key: BackupKey | None  # None: SCM_CLOUD_ENCRYPTION_KEY is not a key
    saved_id: str | None  # of the key that was confirmed last
    need: str | None  # "backups", "copies" or None
    copies: int  # encrypted copies in the cloud that such a key opens
    sealed: bool  # backups go to the cloud sealed with the recovery key

    @property
    def saved(self) -> bool:
        return self.key is not None and self.key.id == self.saved_id

    @property
    def saved_number(self) -> str | None:
        return keys.key_number(self.saved_id) if self.saved_id else None

    @property
    def state(self) -> str:
        if self.key is None:
            return "invalid"
        if self.saved:
            return "saved"
        return "changed" if self.saved_id else "unsaved"


def _current(settings: Settings) -> BackupKey | None:
    try:
        return BackupKey(files_key(settings))
    except crypto.CryptoError:
        return None


def _backups_go(session: Session, settings: Settings) -> bool:
    """Some club sends the backups of the installation to its cloud."""
    if not is_supported(settings):  # PostgreSQL: there are none
        return False
    clubs = session.scalars(
        select(CloudSettings.club_id)
        .join(CloudAccount, CloudAccount.club_id == CloudSettings.club_id)
        .where(
            CloudSettings.backups_mode != BackupMode.OFF.value,
            CloudAccount.status.in_((AccountStatus.CONNECTED.value, AccountStatus.REAUTH.value)),
        )
    )
    return any(ModuleAccess(session, club_id).is_enabled(MODULE) for club_id in clubs)


def _copies(session: Session) -> int:
    """Copies in the connected clouds of all clubs: the key is one for the installation."""
    own_key = and_(CloudObject.area == BACKUPS, CloudObject.storage_key.endswith(SEALED_SUFFIX))
    return int(
        session.scalar(
            select(func.count())
            .select_from(CloudObject)
            .where(
                CloudObject.encrypted,
                CloudObject.remote_id.is_not(None),
                CloudObject.status != ObjectStatus.DELETED.value,
                func.coalesce(CloudObject.last_error, "") != REMOTE_MISSING,
                not_(own_key),
                exists().where(CloudAccount.club_id == CloudObject.club_id),
            )
        )
        or 0
    )


def look(session: Session, settings: Settings) -> Keeping:
    club = mirror.primary_club(session)
    data = (club.settings or {}).get(SETTINGS_KEY) if club is not None else None
    saved = data.get("saved_id") if isinstance(data, dict) else None
    going = _backups_go(session, settings)
    sealed = going and keys.load(settings).active is not None
    copies = _copies(session)
    return Keeping(
        key=_current(settings),
        saved_id=saved if isinstance(saved, str) and saved else None,
        need=None if sealed else "backups" if going else "copies" if copies else None,
        copies=copies,
        sealed=sealed,
    )


def _required(settings: Settings) -> BackupKey:
    key = _current(settings)
    if key is None:
        raise ValidationFailed({"key": "cloud.error_code.encryption_key"})
    return key


def show(session: Session, club_id: str, settings: Settings) -> BackupKey:
    key = _required(settings)
    record(session, "cloud_key_shown", "cloud", club_id, club_id=club_id)
    session.commit()
    return key


def _same(key: BackupKey, answer: str) -> bool:
    """The key or its last group, also as the line ``key-export`` prints."""
    if keys.typed_back(key, answer):
        return True
    try:
        return BackupKey(crypto.parse_key(answer)).id == key.id
    except crypto.CryptoError:
        return False


def confirm(session: Session, club_id: str, settings: Settings, answer: str) -> None:
    key = _required(settings)
    if not _same(key, answer):
        raise ValidationFailed({"answer": "backup.enc.error.answer"})
    club = mirror.primary_club(session)
    assert club is not None  # the caller is signed in to a club
    # A new dict: the JSON column is not change-tracked in place.
    club.settings = {**(club.settings or {}), SETTINGS_KEY: {"saved_id": key.id}}
    record(session, "cloud_key_saved", "cloud", club_id, club_id=club_id)
    session.commit()
