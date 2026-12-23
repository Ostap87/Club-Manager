"""Upload areas known to the cloud module and who may read a file of each area.

Sensitive areas (encrypted before upload by default; switching that off needs an
explicit confirmation):

* ``medical`` - medical certificate scans (health data);
* ``insurance`` - insurance policy scans (identity and policy numbers);
* ``consents`` - signed consent forms and identity documents uploaded with an athlete;
* ``expenses`` - scans of the receipts of the club's expenses;
* any area this module does not know (e.g. added later by another module).

Non-sensitive: ``athletes`` (athlete photos) and ``profiles`` (user photos). Backups are
always encrypted.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService


@dataclass(frozen=True)
class Area:
    key: str
    module: str
    sensitive: bool


AREAS: tuple[Area, ...] = (
    Area("athletes", "athletes", sensitive=False),
    Area("consents", "athletes", sensitive=True),
    Area("medical", "medical", sensitive=True),
    Area("insurance", "insurance", sensitive=True),
    Area("profiles", "profiles", sensitive=False),
    Area("expenses", "expenses", sensitive=True),
)
BY_KEY = {a.key: a for a in AREAS}
BACKUPS = "backups"


def is_sensitive(area: str) -> bool:
    known = BY_KEY.get(area)
    return True if known is None else known.sensitive


def available_areas(session: Session, club_id: str) -> list[Area]:
    """Areas whose module is installed and enabled for the club."""
    access = ModuleAccess(session, club_id)
    return [a for a in AREAS if a.module in registry and access.is_enabled(a.module)]


# ---- read access per area (for coaches; admins may read every file of their club) -------


def _athlete_file(session: Session, ctx: ClubContext, key: str, resource: str, *cols: str) -> bool:
    from app.modules.athletes.models import Athlete
    from app.modules.athletes.queries import scoped

    perms = PermissionService(session, ctx.actor)
    if not perms.can_read(resource):
        return False
    conds = [getattr(Athlete, c) == key for c in cols]
    stmt = select(Athlete.id).where(Athlete.club_id == ctx.club_id, or_(*conds))
    return session.scalar(scoped(stmt, ctx)) is not None


def _medical(session: Session, ctx: ClubContext, key: str) -> bool:
    from app.modules.athletes.models import Athlete
    from app.modules.athletes.queries import scoped
    from app.modules.medical.models import MedicalCertificate
    from app.modules.medical.service import MEDICAL

    if not PermissionService(session, ctx.actor).can_read(MEDICAL):
        return False
    stmt = (
        select(MedicalCertificate.id)
        .join(Athlete, Athlete.id == MedicalCertificate.athlete_id)
        .where(
            MedicalCertificate.club_id == ctx.club_id,
            MedicalCertificate.deleted_at.is_(None),
            MedicalCertificate.file_key == key,
        )
    )
    if session.scalar(scoped(stmt, ctx)) is not None:
        return True
    # A photo from a cabinet that waits for a check: whoever may confirm it.
    from app.modules.medical.uploads import StaffUploads

    waiting = StaffUploads(session, ctx, PermissionService(session, ctx.actor), None).waiting()
    return any(w.upload.file_key == key for w in waiting)


def _insurance(session: Session, ctx: ClubContext, key: str) -> bool:
    from app.modules.athletes.models import Athlete
    from app.modules.athletes.queries import scoped
    from app.modules.insurance.models import InsurancePolicy
    from app.modules.insurance.service import INSURANCE

    if not PermissionService(session, ctx.actor).can_read(INSURANCE):
        return False
    stmt = (
        select(InsurancePolicy.id)
        .join(Athlete, Athlete.id == InsurancePolicy.athlete_id)
        .where(
            InsurancePolicy.club_id == ctx.club_id,
            InsurancePolicy.deleted_at.is_(None),
            InsurancePolicy.scan_key == key,
        )
    )
    return session.scalar(scoped(stmt, ctx)) is not None


def _profiles(session: Session, ctx: ClubContext, key: str) -> bool:
    from app.modules.profiles.models import UserProfile

    stmt = select(UserProfile.id).where(
        UserProfile.club_id == ctx.club_id,
        UserProfile.user_id == ctx.actor.user_id,
        or_(UserProfile.photo_key == key, UserProfile.photo_thumb_key == key),
    )
    return session.scalar(stmt) is not None


def _expenses(session: Session, ctx: ClubContext, key: str) -> bool:
    from app.modules.expenses.models import Expense
    from app.modules.expenses.service import EXPENSE

    if not PermissionService(session, ctx.actor).can_read(EXPENSE):
        return False
    stmt = select(Expense.id).where(
        Expense.club_id == ctx.club_id, Expense.deleted_at.is_(None), Expense.receipt_key == key
    )
    return session.scalar(stmt) is not None


_READERS: dict[str, Callable[[Session, ClubContext, str], bool]] = {
    "athletes": lambda s, c, k: _athlete_file(
        s, c, k, "athlete.core", "photo_key", "photo_thumb_key"
    ),
    "consents": lambda s, c, k: _athlete_file(s, c, k, "athlete.documents", "consent_doc_key"),
    "medical": _medical,
    "insurance": _insurance,
    "profiles": _profiles,
    "expenses": _expenses,
}


def can_read_key(session: Session, ctx: ClubContext, key: str) -> bool:
    """Whether the actor may read the stored file ``key`` (no existence leak: False)."""
    parts = key.split("/")
    if len(parts) < 3 or parts[0] != ctx.club_id:
        return False
    area = parts[1]
    if ctx.actor.is_admin:
        return True
    known = BY_KEY.get(area)
    reader = _READERS.get(area)
    if known is None or reader is None or known.module not in registry:
        return False
    if not ModuleAccess(session, ctx.club_id).is_enabled(known.module, ctx.actor.role):
        return False
    return reader(session, ctx, key)
