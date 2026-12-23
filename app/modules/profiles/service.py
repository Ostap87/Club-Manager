"""Own profile ("Мій профіль") and coach cards with their assignment history."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.contact_ways import MAX_WAYS, WAYS, WAYS_ERROR, clean_ways, usable_ways
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import LEADING_CLUB_ROLES, STAFF_ROLES, User, UserClub
from app.core.rbac.admin_rights import visible_users
from app.core.rbac.service import PermissionDenied
from app.core.storage import Storage, delete_after_commit, new_key, put_for_row
from app.core.storage.images import CropBox, square_photo
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.domain import normalize_email, normalize_phone
from app.modules.athletes.models import Athlete, AthleteStatus, Discipline, MemberClub
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import MemberClubService
from app.modules.profiles.models import CoachAssignment, UserProfile

PROFILE = "profile"
COACH = "coach"
PROFILE_FIELDS = (
    "bio",
    "hobbies",
    "phone",
    "public_email",
    "birth_date",
    "contact_ways",
    "telegram_username",
)
MAX_GROUPS = 12


def _text(raw: Any, limit: int) -> str | None:
    value = str(raw or "").strip()
    return value[:limit] or None


def _date(raw: Any) -> date | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw))


def profile_of(session: Session, user_id: str) -> UserProfile | None:
    return session.scalar(
        select(UserProfile).where(UserProfile.user_id == user_id, UserProfile.deleted_at.is_(None))
    )


# ---- own profile ----------------------------------------------------------------------


@dataclass(frozen=True)
class PhotoUpload:
    data: bytes
    crop: CropBox | None = None


class ProfileService:
    """A user edits only their own profile; the ``profile`` resource gates reading the
    contact details of *other* users (admins always may)."""

    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        storage: Storage,
        *,
        max_upload_mb: int = 15,
        region: str = "UA",
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.storage = storage
        self.max_upload_mb = max_upload_mb
        self.region = region

    def of(self, user_id: str) -> UserProfile | None:
        return profile_of(self.session, user_id)

    def mine(self) -> UserProfile:
        """The actor's profile; a new (unsaved) one if they never filled it in."""
        assert self.ctx.actor.user_id is not None
        return self.of(self.ctx.actor.user_id) or UserProfile(
            user_id=self.ctx.actor.user_id, club_id=self.ctx.club_id
        )

    def clean(self, raw: dict[str, Any], today: date) -> dict[str, Any]:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {
            "bio": _text(raw.get("bio"), 2000),
            "hobbies": _text(raw.get("hobbies"), 500),
        }
        try:
            values["phone"] = normalize_phone(str(raw.get("phone") or ""), self.region)
        except ValueError:
            errors["phone"] = "profiles.error.phone"
        try:
            values["public_email"] = normalize_email(str(raw.get("public_email") or ""))
        except ValueError:
            errors["public_email"] = "profiles.error.email"
        try:
            dob = _date(raw.get("birth_date"))
            if dob is not None and not (date(1900, 1, 1) <= dob <= today):
                errors["birth_date"] = "profiles.error.birth_date"
            values["birth_date"] = dob
        except ValueError:
            errors["birth_date"] = "profiles.error.date"
        tg = str(raw.get("telegram_username") or "").strip().removeprefix("@")
        if tg and not (5 <= len(tg) <= 32 and tg.replace("_", "").isalnum() and tg.isascii()):
            errors["telegram_username"] = "profiles.error.telegram_username"
        values["telegram_username"] = tg or None
        try:
            values["contact_ways"] = usable_ways(
                clean_ways(raw.get("contact_ways")),
                phone=values.get("phone"),
                email=values.get("public_email"),
                telegram=values["telegram_username"],
            )
        except ValueError:
            errors["contact_ways"] = WAYS_ERROR
        if errors:
            raise ValidationFailed(errors)
        return values

    @staticmethod
    def _preferred(channel: Any, profile: UserProfile) -> list[str] | None:
        """``preferred_channel`` of the API before there were several ways: the first one."""
        if not channel:
            return None
        if channel not in WAYS:
            raise ValidationFailed({"preferred_channel": "profiles.error.choice"})
        rest = [w for w in profile.contact_ways or [] if w != channel]
        return [channel, *rest][:MAX_WAYS]

    @staticmethod
    def _shown(wish: Any, profile: UserProfile, phone: str | None) -> datetime | None:
        """When the coach agreed to be shown to families, after this save. The agreement is
        about a number: taken away, the number takes the agreement along."""
        before = profile.shown_to_families_at
        if wish is None:
            return before if phone else None
        if not wish:
            return None
        if not phone and before is None:
            raise ValidationFailed({"shown_to_families": "profiles.error.families_phone"})
        return (before or utcnow()) if phone else None

    def save(
        self,
        raw: dict[str, Any],
        *,
        photo: PhotoUpload | None = None,
        remove_photo: bool = False,
        today: date | None = None,
        partial: bool = False,
    ) -> UserProfile:
        """Update the actor's own profile. ``partial`` (API PATCH): absent keys keep
        their current values. ``shown_to_families`` (a coach agrees that families see the
        number) is kept while it is not said, in a form too."""
        profile = self.mine()
        sent = raw
        if partial:
            raw = {k: raw[k] if k in raw else getattr(profile, k) for k in PROFILE_FIELDS}
            if "preferred_channel" in sent and "contact_ways" not in sent:
                raw["contact_ways"] = self._preferred(sent["preferred_channel"], profile)
        elif "contact_ways" not in raw:
            raw = {**raw, "contact_ways": profile.contact_ways}
        values = self.clean(raw, today or self.ctx.today())
        values["shown_to_families_at"] = self._shown(
            sent.get("shown_to_families"), profile, values["phone"]
        )
        old_files: list[str | None] = []
        if photo is not None:
            processed = square_photo(photo.data, crop=photo.crop, max_mb=self.max_upload_mb)
            full = new_key(profile.club_id, "profiles", "jpg")
            thumb = new_key(profile.club_id, "profiles", "jpg")
            put_for_row(self.session, self.storage, full, processed.full)
            put_for_row(self.session, self.storage, thumb, processed.thumb)
            old_files = [profile.photo_key, profile.photo_thumb_key]
            values["photo_key"], values["photo_thumb_key"] = full, thumb
        elif remove_photo:
            old_files = [profile.photo_key, profile.photo_thumb_key]
            values["photo_key"] = values["photo_thumb_key"] = None
        for k, v in values.items():
            setattr(profile, k, v)
        if profile not in self.session:
            self.session.add(profile)
        self.session.flush()
        delete_after_commit(self.session, self.storage, old_files)
        return profile


# ---- coaches ----------------------------------------------------------------------------


class AssignmentRepository(TenantRepository[CoachAssignment]):
    model = CoachAssignment


@dataclass
class CoachCard:
    user: User
    profile: UserProfile | None
    current: list[CoachAssignment] = field(default_factory=list)
    past: list[CoachAssignment] = field(default_factory=list)
    upcoming: list[CoachAssignment] = field(default_factory=list)

    @property
    def is_current(self) -> bool:
        return bool(self.current)

    @property
    def disciplines(self) -> list[Discipline]:
        seen: dict[str, Discipline] = {}
        for a in self.current or self.past:
            for d in a.disciplines:
                if d.is_active:  # switched off club-wide
                    seen.setdefault(d.id, d)
        return sorted(seen.values(), key=lambda d: (d.sort_order, d.name))

    @property
    def groups(self) -> list[str]:
        out: list[str] = []
        for a in self.current or self.past:
            out += [g for g in a.groups or [] if g not in out]
        return out

    @property
    def clubs(self) -> list[MemberClub]:
        seen: dict[str, MemberClub] = {}
        for a in self.current or self.past:
            seen.setdefault(a.member_club_id, a.member_club)
        return list(seen.values())

    @property
    def since(self) -> date | None:
        dates = [a.since for a in self.current + self.past]
        return min(dates) if dates else None

    @property
    def until(self) -> date | None:
        """End of the last assignment of a former coach."""
        ends = [a.until for a in self.past if a.until]
        return max(ends) if ends and not self.current else None


class CoachService:
    """Coach cards (read with ``coach.read``) and the admin-managed assignments."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = AssignmentRepository(session, ctx)

    # ---- reading ------------------------------------------------------------------------

    def club_users(self) -> list[User]:
        """Active staff of this club (an admin may coach too)."""
        return list(
            self.session.scalars(
                select(User)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.ctx.club_id,
                    UserClub.club_role.in_(LEADING_CLUB_ROLES),
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    visible_users(self.ctx.actor),
                )
                .order_by(User.display_name)
            )
        )

    def is_member(self, user_id: str) -> bool:
        return (
            self.session.scalar(
                select(UserClub.user_id).where(
                    UserClub.user_id == user_id,
                    UserClub.club_id == self.ctx.club_id,
                    UserClub.role.in_(STAFF_ROLES),
                )
            )
            is not None
        )

    def assignments(
        self, *, user_id: str | None = None, include_deleted: bool = False
    ) -> Sequence[CoachAssignment]:
        stmt = self.repo.query(include_deleted=include_deleted)
        if user_id:
            stmt = stmt.where(CoachAssignment.user_id == user_id)
        return self.repo.list(
            stmt.order_by(CoachAssignment.since.desc(), CoachAssignment.created_at.desc())
        )

    def get(self, id_: str, *, include_deleted: bool = False) -> CoachAssignment:
        return self.repo.get(id_, include_deleted=include_deleted)

    def cards(self, today: date, *, former: bool = False) -> list[CoachCard]:
        """Current coaches (and, with ``former``, everyone who coached here before)."""
        by_user: dict[str, list[CoachAssignment]] = {}
        for a in self.assignments():
            by_user.setdefault(a.user_id, []).append(a)
        users = {
            u.id: u
            for u in self.session.scalars(
                select(User).where(User.id.in_(by_user), User.deleted_at.is_(None))
            )
        }
        profiles = {
            p.user_id: p
            for p in self.session.scalars(
                select(UserProfile).where(
                    UserProfile.user_id.in_(by_user), UserProfile.deleted_at.is_(None)
                )
            )
        }
        cards = []
        for uid, items in by_user.items():
            if uid not in users:
                continue
            card = self._card(users[uid], profiles.get(uid), items, today)
            if card.is_current or (former and card.past and not card.upcoming):
                cards.append(card)
        return sorted(cards, key=lambda c: (not c.is_current, c.user.display_name.casefold()))

    def card(self, user_id: str, today: date) -> CoachCard:
        items = list(self.assignments(user_id=user_id))
        user = self.session.get(User, user_id)
        if not items or user is None or user.deleted_at is not None:
            raise NotFound(f"coach {user_id}")
        return self._card(user, profile_of(self.session, user_id), items, today)

    @staticmethod
    def _card(
        user: User, profile: UserProfile | None, items: Iterable[CoachAssignment], today: date
    ) -> CoachCard:
        card = CoachCard(user=user, profile=profile)
        for a in items:
            if a.is_current(today):
                card.current.append(a)
            elif a.since > today:
                card.upcoming.append(a)
            else:
                card.past.append(a)
        return card

    def athlete_counts(
        self, clubs: Iterable[MemberClub], can_read_athletes: bool
    ) -> dict[str, int]:
        """Athletes (not left) per member club, only for clubs the viewer may see."""
        if not can_read_athletes:
            return {}
        visible = {c.id for c in MemberClubService(self.session, self.ctx).visible()}
        ids = [c.id for c in clubs if c.id in visible]
        if not ids:
            return {}
        stmt = scoped(
            select(Athlete.member_club_id, func.count(Athlete.id))
            .where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status != AthleteStatus.LEFT.value,
                Athlete.member_club_id.in_(ids),
            )
            .group_by(Athlete.member_club_id),
            self.ctx,
        )
        counts = {cid: 0 for cid in ids}
        counts.update({str(cid): int(n) for cid, n in self.session.execute(stmt)})
        return counts

    def for_athlete(self, athlete: Athlete, today: date) -> list[CoachCard]:
        """Current coaches of the athlete's member club for the athlete's disciplines
        (an assignment without disciplines covers all of them)."""
        if athlete.live_club is None:
            return []
        mine = {d.id for d in athlete.disciplines}
        stmt = self.repo.query().where(
            CoachAssignment.member_club_id == athlete.member_club_id,
            CoachAssignment.since <= today,
            (CoachAssignment.until.is_(None)) | (CoachAssignment.until >= today),
        )
        cards: dict[str, CoachCard] = {}
        for a in self.repo.list(stmt):
            covered = {d.id for d in a.disciplines}
            if covered and mine and not covered & mine:
                continue
            user = self.session.get(User, a.user_id)
            if user is None or user.deleted_at is not None:
                continue
            card = cards.setdefault(
                a.user_id,
                CoachCard(user=user, profile=profile_of(self.session, a.user_id)),
            )
            card.current.append(a)
        return sorted(cards.values(), key=lambda c: c.user.display_name.casefold())

    # ---- managing (admin only) ------------------------------------------------------------

    def _require_admin(self, action: str) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied(f"{COACH}.{action}")

    def clean(self, raw: dict[str, Any], existing: CoachAssignment | None = None) -> dict[str, Any]:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}
        user_id = str(raw.get("user_id") or (existing.user_id if existing else "")).strip()
        if not user_id or not self.is_member(user_id):
            errors["user_id"] = "profiles.error.user"
        values["user_id"] = user_id
        club_id = str(raw.get("member_club_id") or "").strip()
        club = MemberClubService(self.session, self.ctx).find(club_id) if club_id else None
        if club is None:
            errors["member_club_id"] = "profiles.error.required"
        values["member_club_id"] = club_id
        try:
            since = _date(raw.get("since"))
            if since is None:
                errors["since"] = "profiles.error.required"
            values["since"] = since
        except ValueError:
            errors["since"] = "profiles.error.date"
            since = None
        try:
            until = _date(raw.get("until"))
            if until is not None and since is not None and until < since:
                errors["until"] = "profiles.error.until_before_since"
            values["until"] = until
        except ValueError:
            errors["until"] = "profiles.error.date"
        groups_raw = raw.get("groups") or []
        if isinstance(groups_raw, str):
            groups_raw = groups_raw.splitlines()
        groups = []
        for g in groups_raw:
            g = " ".join(str(g).split())[:80]
            if g and g not in groups:
                groups.append(g)
        if len(groups) > MAX_GROUPS:
            errors["groups"] = "profiles.error.groups"
        values["groups"] = groups
        values["note"] = _text(raw.get("note"), 500)
        wanted = [str(d) for d in raw.get("disciplines") or [] if d]
        found = list(
            self.session.scalars(
                select(Discipline).where(
                    Discipline.club_id == self.ctx.club_id,
                    Discipline.deleted_at.is_(None),
                    Discipline.id.in_(wanted),
                )
            )
        )
        if len(found) != len(set(wanted)):
            errors["disciplines"] = "profiles.error.choice"
        values["disciplines"] = found
        if errors:
            raise ValidationFailed(errors)
        return values

    def _set_disciplines(self, a: CoachAssignment, disciplines: list[Discipline]) -> None:
        before = sorted(d.name for d in a.disciplines)
        after = sorted(d.name for d in disciplines)
        a.disciplines = disciplines
        if before != after:
            self.session.flush()
            record(
                self.session,
                "update",
                "coach_assignment",
                a.id,
                changes={"disciplines": [before, after]},
            )

    def create(self, raw: dict[str, Any]) -> CoachAssignment:
        self._require_admin("create")
        values = self.clean(raw)
        disciplines = values.pop("disciplines")
        a = self.repo.add(CoachAssignment(**values))
        self.session.flush()
        self._set_disciplines(a, disciplines)
        return a

    def update(self, a: CoachAssignment, raw: dict[str, Any]) -> CoachAssignment:
        self._require_admin("update")
        merged = {
            "user_id": a.user_id,
            "member_club_id": a.member_club_id,
            "since": a.since,
            "until": a.until,
            "groups": a.groups,
            "note": a.note,
            "disciplines": [d.id for d in a.disciplines],
            **raw,
        }
        values = self.clean(merged, a)
        disciplines = values.pop("disciplines")
        for k, v in values.items():
            if getattr(a, k) != v:
                setattr(a, k, v)
        self._set_disciplines(a, disciplines)
        return a

    def close(self, a: CoachAssignment, on: date) -> CoachAssignment:
        """End an assignment (the coach stops coaching there); history is kept."""
        self._require_admin("update")
        if a.until is not None and a.until <= on:
            return a
        a.until = max(on, a.since)
        return a

    def delete(self, a: CoachAssignment) -> None:
        self.repo.soft_delete(a)

    def restore(self, a: CoachAssignment) -> None:
        self.repo.restore(a)
