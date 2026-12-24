"""Helpers: privacy rules, validation, sharing and CSV export.

Privacy model (applies to everyone, club admins and the super-admin included):

* every helper belongs to the list of the user who created it (``owner_user_id``);
* a list is visible only to its owner and to users the owner shared it with
  (:class:`HelperShare`, level ``read`` or ``write``);
* ``write`` grantees may add, edit, archive and restore entries of that list, but never
  reshare it; only the owner manages shares;
* anything outside the actor's visible lists is reported as "not found" so ids of other
  people's entries cannot be probed.

The module itself is gated by the RBAC resource ``helper``: any level >= read (admins
always) lets a user keep their own list and see lists shared with them.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import Role, User, UserClub
from app.core.rbac.admin_rights import visible_users
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import csv_safe
from app.core.search import matches, words
from app.core.tenancy import NotFound
from app.core.watch import count_export
from app.modules.athletes.domain import format_phone, normalize_email, normalize_phone
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import phone_digits
from app.modules.athletes.queries import search as athlete_search
from app.modules.athletes.service import CORE as ATHLETE_CORE
from app.modules.athletes.service import AthleteRepository
from app.modules.helpers.models import Helper, HelperArea, HelperShare, ShareLevel

HELPER = "helper"
AREAS: tuple[str, ...] = tuple(a.value for a in HelperArea)
LEVELS: tuple[str, ...] = tuple(lv.value for lv in ShareLevel)
OWNER = "owner"
TELEGRAM_RE = re.compile(r"^@?[A-Za-z0-9_]{5,32}$")
PRIVATE_FIELDS = (
    "first_name",
    "last_name",
    "athlete_id",
    "areas",
    "phone",
    "telegram",
    "email",
    "notes",
    "organization",
    "position",
    "place",
)
FIELDS = ("is_active", *PRIVATE_FIELDS)
REDACTED = "***"
ATHLETE_OPTIONS_LIMIT = 20


def _text(raw: Any, limit: int) -> str | None:
    value = str(raw or "").strip()
    return value[:limit] or None


def _bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "on", "yes")


def _areas(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for item in items:
        code = str(item).strip()
        if code and code not in out:
            out.append(code)
    return out


def normalize_telegram(raw: Any) -> str | None:
    """``@user_name`` or ``user_name`` -> ``user_name``; raises ValueError when invalid."""
    value = str(raw or "").strip()
    if not value:
        return None
    if not TELEGRAM_RE.match(value):
        raise ValueError(value)
    return value.removeprefix("@")


@dataclass(frozen=True)
class SharedList:
    """A list somebody shared with the actor."""

    owner_user_id: str
    owner_name: str
    level: str
    helpers: Sequence[Helper]


class HelperService:
    def __init__(self, session: Session, ctx: ClubContext, *, region: str = "UA") -> None:
        self.session = session
        self.ctx = ctx
        self.region = region
        self.perms = PermissionService(session, ctx.actor)
        self._levels: dict[str, str] | None = None

    # ---- access --------------------------------------------------------------------

    def require_module(self) -> None:
        self.perms.require(f"{HELPER}.read")

    @property
    def me(self) -> str:
        if not self.ctx.actor.user_id:
            raise PermissionDenied(f"{HELPER}.read")
        return self.ctx.actor.user_id

    def levels(self) -> dict[str, str]:
        """owner user id -> the actor's access to that list (``owner``/``write``/``read``)."""
        if self._levels is None:
            levels = {self.me: OWNER}
            for s in self._incoming_shares():
                levels.setdefault(s.owner_user_id, s.level)
            self._levels = levels
        return self._levels

    def access(self, owner_user_id: str) -> str | None:
        return self.levels().get(owner_user_id)

    def can_write(self, owner_user_id: str) -> bool:
        return self.access(owner_user_id) in (OWNER, ShareLevel.WRITE.value)

    def require_write(self, owner_user_id: str) -> None:
        level = self.access(owner_user_id)
        if level is None:
            raise NotFound(f"helper list {owner_user_id}")
        if level not in (OWNER, ShareLevel.WRITE.value):
            raise PermissionDenied(f"{HELPER}.update")

    def _incoming_shares(self) -> list[HelperShare]:
        return list(
            self.session.scalars(
                select(HelperShare).where(
                    HelperShare.club_id == self.ctx.club_id,
                    HelperShare.grantee_user_id == self.me,
                    HelperShare.owner_user_id != self.me,
                    HelperShare.deleted_at.is_(None),
                )
            )
        )

    # ---- reading ---------------------------------------------------------------------

    def query(self, *, include_archived: bool = False) -> Select[Any]:
        """Helpers of the lists visible to the actor, never anything else."""
        stmt = select(Helper).where(
            Helper.club_id == self.ctx.club_id,
            Helper.owner_user_id.in_(list(self.levels())),
        )
        if not include_archived:
            stmt = stmt.where(Helper.deleted_at.is_(None))
        return stmt

    def get(self, helper_id: str) -> Helper:
        obj: Helper | None = self.session.scalar(
            self.query(include_archived=True).where(Helper.id == helper_id)
        )
        if obj is None:
            raise NotFound(f"Helper {helper_id}")
        return obj

    def entries(
        self,
        owner_user_id: str | None = None,
        *,
        q: str = "",
        area: str = "",
        archived: bool = False,
    ) -> list[Helper]:
        owner = owner_user_id or self.me
        if self.access(owner) is None:
            raise NotFound(f"helper list {owner}")
        stmt = self.query(include_archived=True).where(Helper.owner_user_id == owner)
        stmt = stmt.where(
            Helper.deleted_at.is_not(None) if archived else Helper.deleted_at.is_(None)
        )
        rows: list[Helper] = list(self.session.scalars(stmt))
        # Filtered in Python: SQLite lower() is ASCII-only, Cyrillic names need folding.
        if q.strip():
            terms, digits = words(q), phone_digits(q)
            rows = [
                h
                for h in rows
                if (terms and matches(terms, h.full_name, h.organization, h.position, h.place))
                or (digits and digits in (h.phone or "").replace("+", ""))
            ]
        if area in AREAS:
            rows = [h for h in rows if area in (h.areas or [])]
        # Python sort for the same reason.
        return sorted(rows, key=lambda h: (h.full_name.casefold(), h.id))

    @staticmethod
    def grouped(rows: Sequence[Helper]) -> list[tuple[str, list[Helper]]]:
        """Entries by organization (a venue, a company), in name order; people without one
        come first under an empty name. One group only when nobody has an organization."""
        groups: dict[str, tuple[str, list[Helper]]] = {}
        for h in rows:
            name = (h.organization or "").strip()
            groups.setdefault(name.casefold(), (name, []))[1].append(h)
        return [groups[k] for k in sorted(groups)]

    def shared_with_me(self) -> list[SharedList]:
        shares = self._incoming_shares()
        names = self.user_names(s.owner_user_id for s in shares)
        out = [
            SharedList(
                owner_user_id=s.owner_user_id,
                owner_name=names.get(s.owner_user_id, ""),
                level=s.level,
                helpers=self.entries(s.owner_user_id),
            )
            for s in shares
        ]
        return sorted(out, key=lambda x: x.owner_name.casefold())

    def linked_to(self, athlete_id: str) -> list[Helper]:
        return list(self.session.scalars(self.query().where(Helper.athlete_id == athlete_id)))

    def user_names(self, ids: Iterable[str]) -> dict[str, str]:
        wanted = {i for i in ids if i}
        if not wanted:
            return {}
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(wanted)))
        return {uid: name for uid, name in rows}

    # ---- athletes ----------------------------------------------------------------------

    def can_read_athletes(self) -> bool:
        return self.perms.can_read(ATHLETE_CORE)

    def athlete(self, athlete_id: str | None) -> Athlete | None:
        """The linked athlete if the actor may see it, else None."""
        if not athlete_id or not self.can_read_athletes():
            return None
        try:
            return AthleteRepository(self.session, self.ctx).get(athlete_id)
        except NotFound:
            return None

    def athlete_options(self, q: str) -> list[dict[str, str]]:
        if not self.can_read_athletes():
            return []
        repo = AthleteRepository(self.session, self.ctx)
        stmt = repo.query()
        if q.strip():
            stmt = stmt.where(athlete_search(q))
        stmt = stmt.order_by(Athlete.sort_name).limit(ATHLETE_OPTIONS_LIMIT)
        return [{"id": a.id, "name": a.full_name} for a in repo.list(stmt)]

    # ---- writing -----------------------------------------------------------------------

    def clean(
        self, raw: Mapping[str, Any], *, partial: bool = False, current: Helper | None = None
    ) -> dict[str, Any]:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}

        def given(key: str) -> bool:
            return not partial or key in raw

        if given("first_name"):
            values["first_name"] = _text(raw.get("first_name"), 100)
            if not values["first_name"]:
                errors["first_name"] = "helpers.error.first_name"
        if given("last_name"):
            values["last_name"] = _text(raw.get("last_name"), 100)
        if given("phone"):
            try:
                values["phone"] = normalize_phone(str(raw.get("phone") or ""), self.region)
            except ValueError:
                errors["phone"] = "helpers.error.phone"
        if given("telegram"):
            try:
                values["telegram"] = normalize_telegram(raw.get("telegram"))
            except ValueError:
                errors["telegram"] = "helpers.error.telegram"
        if given("email"):
            try:
                values["email"] = normalize_email(str(raw.get("email") or ""))
            except ValueError:
                errors["email"] = "helpers.error.email"
        if given("areas"):
            areas = _areas(raw.get("areas"))
            if any(a not in AREAS for a in areas):
                errors["areas"] = "helpers.error.areas"
            values["areas"] = [a for a in AREAS if a in areas]
        if given("notes"):
            values["notes"] = _text(raw.get("notes"), 4000)
        for key, limit in (("organization", 200), ("position", 150), ("place", 300)):
            if given(key):
                values[key] = _text(raw.get(key), limit)
        if given("is_active"):
            values["is_active"] = _bool(raw.get("is_active"))
        if given("athlete_id"):
            athlete_id = _text(raw.get("athlete_id"), 26)
            unchanged = current is not None and athlete_id == current.athlete_id
            if athlete_id and not unchanged and self.athlete(athlete_id) is None:
                errors["athlete_id"] = "helpers.error.athlete"
            values["athlete_id"] = athlete_id
        if errors:
            raise ValidationFailed(errors)
        return values

    def create(self, raw: Mapping[str, Any], *, owner_user_id: str | None = None) -> Helper:
        owner = owner_user_id or self.me
        self.require_write(owner)
        values = self.clean(raw)
        if "is_active" not in raw:
            values["is_active"] = True
        h = Helper(club_id=self.ctx.club_id, owner_user_id=owner, **values)
        self.session.add(h)
        self.session.flush()
        return h

    def update(self, h: Helper, raw: Mapping[str, Any], *, partial: bool = False) -> Helper:
        self.require_write(h.owner_user_id)
        values = self.clean(raw, partial=partial, current=h)
        changed = [f for f in PRIVATE_FIELDS if f in values and values[f] != getattr(h, f)]
        for k, v in values.items():
            setattr(h, k, v)
        if changed:
            # Excluded from the automatic diff: record only *that* they changed.
            record(
                self.session,
                "update",
                "helper",
                h.id,
                changes={f: [REDACTED, REDACTED] for f in changed},
            )
        self.session.flush()
        return h

    def archive(self, h: Helper) -> Helper:
        """Soft delete by the owner or a write grantee (a private list: no admin needed)."""
        self.require_write(h.owner_user_id)
        if h.deleted_at is None:
            h.deleted_at = utcnow()
            self.session.flush()
        return h

    def restore(self, h: Helper) -> Helper:
        self.require_write(h.owner_user_id)
        if h.deleted_at is not None:
            h.deleted_at = None
            self.session.flush()
        return h

    # ---- shares ------------------------------------------------------------------------

    def my_shares(self) -> list[HelperShare]:
        return list(
            self.session.scalars(
                select(HelperShare)
                .where(
                    HelperShare.club_id == self.ctx.club_id,
                    HelperShare.owner_user_id == self.me,
                    HelperShare.deleted_at.is_(None),
                )
                .order_by(HelperShare.created_at)
            )
        )

    def share_candidates(self) -> list[User]:
        """Active admins and coaches of the club, except the actor."""
        return list(
            self.session.scalars(
                select(User)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.ctx.club_id,
                    UserClub.role.in_((Role.ADMIN.value, Role.COACH.value)),
                    User.id != self.me,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    visible_users(self.ctx.actor),
                )
                .order_by(User.display_name)
            )
        )

    def share(self, grantee_user_id: str, level: str) -> HelperShare:
        """Share the actor's own list (never somebody else's) with a user of the club."""
        level = str(level or "").strip()
        if level not in LEVELS:
            raise ValidationFailed({"level": "helpers.error.level"})
        grantee = str(grantee_user_id or "").strip()
        if not grantee or grantee not in {u.id for u in self.share_candidates()}:
            raise ValidationFailed({"grantee_user_id": "helpers.error.grantee"})
        existing = self.session.scalar(
            select(HelperShare).where(
                HelperShare.club_id == self.ctx.club_id,
                HelperShare.owner_user_id == self.me,
                HelperShare.grantee_user_id == grantee,
            )
        )
        if existing is None:
            existing = HelperShare(
                club_id=self.ctx.club_id,
                owner_user_id=self.me,
                grantee_user_id=grantee,
                level=level,
            )
            self.session.add(existing)
        else:
            existing.level = level
            existing.deleted_at = None
        self.session.flush()
        return existing

    def get_share(self, share_id: str) -> HelperShare:
        obj = self.session.scalar(
            select(HelperShare).where(
                HelperShare.id == share_id,
                HelperShare.club_id == self.ctx.club_id,
                HelperShare.owner_user_id == self.me,
                HelperShare.deleted_at.is_(None),
            )
        )
        if obj is None:
            raise NotFound(f"HelperShare {share_id}")
        return obj

    def revoke(self, share: HelperShare) -> None:
        if share.owner_user_id != self.me:
            raise NotFound(f"HelperShare {share.id}")
        share.deleted_at = utcnow()
        self.session.flush()

    # ---- export ------------------------------------------------------------------------

    def export_csv(self, t: Any) -> tuple[bytes, int]:
        """The actor's own active list as CSV (UTF-8 BOM, ``;``, CRLF)."""
        rows = self.entries()
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        header = [
            "helpers.field.last_name",
            "helpers.field.first_name",
            "helpers.field.organization",
            "helpers.field.position",
            "helpers.field.place",
            "helpers.field.phone",
            "helpers.field.telegram",
            "helpers.field.email",
            "helpers.field.areas",
            "helpers.field.is_active",
            "helpers.field.athlete",
            "helpers.field.notes",
        ]
        w.writerow([csv_safe(t.gettext(k)) for k in header])
        for h in rows:
            athlete = self.athlete(h.athlete_id)
            w.writerow(
                [
                    csv_safe(v)
                    for v in (
                        h.last_name or "",
                        h.first_name,
                        h.organization or "",
                        h.position or "",
                        h.place or "",
                        format_phone(h.phone),
                        f"@{h.telegram}" if h.telegram else "",
                        h.email or "",
                        ", ".join(t.gettext(f"helpers.area.{a}") for a in h.areas or []),
                        t.gettext("common.yes" if h.is_active else "common.no"),
                        athlete.full_name if athlete else "",
                        h.notes or "",
                    )
                ]
            )
        record(self.session, "export", "helper", None, summary=f"helpers.csv rows={len(rows)}")
        count_export(self.session, len(rows))
        return ("\ufeff" + buf.getvalue()).encode("utf-8"), len(rows)
