"""The public form "sign up for a trial": the links an administrator gives out, and what
happens when somebody who is not signed in sends the form.

The form is open to the whole internet, so it protects itself: CSRF (core, with the
pre-session cookie), a hidden field that people leave empty (``HONEYPOT``), a limit of
requests per network address and per link (counted from the stored trials), a size limit
on every field and on the whole request, phone and e-mail validation, and no files.

What it answers never tells whether the person was already in the club: a request with
the phone or the e-mail and the birth date of an athlete of the club becomes a new trial
of that athlete (``possible_duplicate``), and the answer is the same thanks either way.
Parents often type their own phone for each of their children: a request whose contact
matches an athlete born on another day is another person, so it gets its own athlete,
still marked ``possible_duplicate`` with the athlete it resembles (``SIMILAR_KEY``).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor
from app.core.clock import club_context
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import Club
from app.core.modules.registry import ModuleAccess
from app.core.options import ClubOptions
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import AthleteService, MemberClubService
from app.modules.groups.models import TrainingGroup
from app.modules.trials.models import Trial, TrialLink, TrialSource, TrialStatus
from app.modules.trials.options import PRICE, PRIVACY_URL
from app.modules.trials.service import (
    MODULE,
    GroupChoice,
    TrialRequested,
    clean_person,
    group_choices_of,
)

PUBLIC_PATH = "/trial/"
PUBLIC_API_PATH = "/api/v1/trials/public/"
# The hidden field: a person never sees it, a robot fills it in.
HONEYPOT = "website"
# Requests in an hour from one network address, and through one link.
PER_IP_HOUR = 5
PER_LINK_HOUR = 30
# The whole request: a few short fields, never a file.
MAX_BODY = 16 * 1024
COMMENT_MAX = 1000
# How far ahead the preferred day may be.
PREFERRED_AHEAD_DAYS = 180
# Who the audit log names for what the form writes.
PUBLIC_ACTOR_NAME = "public form"
# ``request_data`` of a trial whose new athlete shares a contact with another athlete.
SIMILAR_KEY = "similar_athlete_id"


# One request at a time between the rate check and the commit, so parallel requests from
# one address cannot all pass the check before any of them is stored (one process; the
# program runs as a single local server).
SUBMIT_LOCK = threading.Lock()


class RateLimited(Exception):
    """Too many requests from this address or through this link in the last hour."""


def new_token() -> str:
    """A long random address: 43 characters, about 256 bits."""
    return secrets.token_urlsafe(32)


def hash_ip(settings: Settings, ip: str) -> str:
    key = settings.resolved_secret_key().encode()
    return hmac.new(key, f"trial-ip:{ip}".encode(), hashlib.sha256).hexdigest()[:64]


def find_link(session: Session, token: str) -> TrialLink:
    """The active link of ``token`` while the module is on for its club and its member
    club exists; else ``NotFound`` (404: a switched-off, replaced or unknown address
    looks the same)."""
    if not token or len(token) > 64:
        raise NotFound("TrialLink")
    link = session.scalar(
        select(TrialLink).where(
            TrialLink.token == token,
            TrialLink.is_active.is_(True),
            TrialLink.deleted_at.is_(None),
        )
    )
    if link is None or not ModuleAccess(session, link.club_id).is_enabled(MODULE):
        raise NotFound("TrialLink")
    if link.member_club_id is not None:
        club = session.get(MemberClub, link.member_club_id)
        if club is None or club.deleted_at is not None or not club.is_active:
            raise NotFound("TrialLink")
    elif has_member_clubs(session, link.club_id):
        # A whole-club link given out before the club had member clubs: its requests
        # would belong to no member club, so no coach would see them.
        raise NotFound("TrialLink")
    return link


def has_member_clubs(session: Session, club_id: str) -> bool:
    """Whether the club has an active member club (then every link is a member club's)."""
    found = session.scalar(
        select(MemberClub.id)
        .where(
            MemberClub.club_id == club_id,
            MemberClub.deleted_at.is_(None),
            MemberClub.is_active.is_(True),
        )
        .limit(1)
    )
    return found is not None


# ---- the administrator: links ------------------------------------------------------------


class _LinkRepo(TenantRepository[TrialLink]):
    model = TrialLink


@dataclass
class LinkRow:
    member_club: MemberClub | None
    link: TrialLink | None
    # An active link that no longer opens (its member club was switched off or removed,
    # or it is a whole-club link of a club that has member clubs now): listed so the
    # administrator can switch it off, never replaced.
    stale: bool = False


class LinkService:
    """Only administrators give out, replace and switch off links."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)
        self.repo = _LinkRepo(session, ctx)

    def _active(self) -> dict[str | None, TrialLink]:
        stmt = self.repo.query().where(TrialLink.is_active.is_(True))
        return {link.member_club_id: link for link in self.repo.list(stmt)}

    def rows(self) -> list[LinkRow]:
        """One row per active member club; a club without member clubs has one row for
        the whole club."""
        self.perms.require_admin()
        active = self._active()
        clubs = MemberClubService(self.session, self.ctx).list(active_only=True)
        if not clubs:
            return [LinkRow(None, active.get(None))]
        rows = [LinkRow(c, active.get(c.id)) for c in clubs]
        listed = {c.id for c in clubs}
        for club_id, link in active.items():
            if club_id not in listed:
                member = self.session.get(MemberClub, club_id) if club_id else None
                rows.append(LinkRow(member, link, stale=True))
        return rows

    def _club(self, member_club_id: str | None) -> str | None:
        clubs = MemberClubService(self.session, self.ctx).list(active_only=True)
        if not member_club_id:
            if clubs:
                raise ValidationFailed({"member_club_id": "trials.error.member_club"})
            return None
        if member_club_id not in {c.id for c in clubs}:
            raise ValidationFailed({"member_club_id": "trials.error.member_club"})
        return member_club_id

    def switch_on(self, member_club_id: str | None, *, replace: bool = False) -> TrialLink:
        """The active link of the member club; ``replace``: a new address, the old one
        stops at once. Switching on a club that has a link keeps that link."""
        self.perms.require_admin()
        club_id = self._club(member_club_id)
        current = self._active().get(club_id)
        if current is not None and not replace:
            return current
        if current is not None:
            current.is_active = False
        link = self.repo.add(TrialLink(member_club_id=club_id, token=new_token(), is_active=True))
        self.session.flush()
        return link

    def switch_off(self, link_id: str) -> TrialLink:
        self.perms.require_admin()
        link = self.repo.get(link_id)
        link.is_active = False
        self.session.flush()
        return link

    def link(self, link_id: str) -> TrialLink:
        self.perms.require_admin()
        return self.repo.get(link_id)


# ---- the person who is not signed in ----------------------------------------------------


@dataclass
class FormInfo:
    club_name: str
    member_club_name: str
    groups: list[GroupChoice]
    privacy_url: str
    today: date


def _actor(club_id: str, ip: str | None) -> Actor:
    return Actor(user_id=None, display_name=PUBLIC_ACTOR_NAME, club_id=club_id, role=None, ip=ip)


def privacy_url(session: Session, club_id: str) -> str:
    value = str(ClubOptions(session, club_id).get(PRIVACY_URL) or "").strip()
    return value if value.startswith(("https://", "http://")) else ""


class PublicForm:
    def __init__(
        self, session: Session, settings: Settings, link: TrialLink, ip: str | None = None
    ) -> None:
        self.session = session
        self.settings = settings
        self.link = link
        self.ip = ip
        self.ctx = club_context(session, link.club_id, _actor(link.club_id, ip))

    def info(self) -> FormInfo:
        club = self.session.get(Club, self.link.club_id)
        member = (
            self.session.get(MemberClub, self.link.member_club_id)
            if self.link.member_club_id
            else None
        )
        return FormInfo(
            club_name=club.name if club else "",
            member_club_name=member.name if member else "",
            groups=self.groups(),
            privacy_url=privacy_url(self.session, self.link.club_id),
            today=self.ctx.today(),
        )

    def groups(self) -> list[GroupChoice]:
        if not ModuleAccess(self.session, self.link.club_id).is_enabled("groups"):
            return []
        return group_choices_of(self.session, self.ctx, self.link.member_club_id)

    # ---- checks -------------------------------------------------------------------------

    def check_rate(self) -> None:
        since = utcnow() - timedelta(hours=1)
        if self.ip:
            sent = self.session.scalar(
                select(func.count(Trial.id)).where(
                    Trial.ip_hash == hash_ip(self.settings, self.ip), Trial.created_at >= since
                )
            )
            if int(sent or 0) >= PER_IP_HOUR:
                raise RateLimited()
        through = self.session.scalar(
            select(func.count(Trial.id)).where(
                Trial.link_id == self.link.id, Trial.created_at >= since
            )
        )
        if int(through or 0) >= PER_LINK_HOUR:
            raise RateLimited()

    @staticmethod
    def is_robot(raw: Mapping[str, Any]) -> bool:
        return bool(str(raw.get(HONEYPOT) or "").strip())

    def clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}
        today = self.ctx.today()
        person = clean_person(raw, errors, today, require_phone=True)
        group_id = str(raw.get("group_id") or "").strip()
        group: TrainingGroup | None = None
        if group_id:
            group = next((c.group for c in self.groups() if c.group.id == group_id), None)
            if group is None:
                errors["group_id"] = "trials.error.group"
        preferred: date | None = None
        preferred_raw = str(raw.get("preferred_date") or "").strip()
        if preferred_raw:
            try:
                preferred = date.fromisoformat(preferred_raw[:10])
            except ValueError:
                errors["preferred_date"] = "trials.error.date"
            else:
                if preferred < today:
                    errors["preferred_date"] = "trials.error.past"
                elif preferred > today + timedelta(days=PREFERRED_AHEAD_DAYS):
                    errors["preferred_date"] = "trials.error.date_far"
        comment = str(raw.get("comment") or "").strip()
        if len(comment) > COMMENT_MAX:
            errors["comment"] = "trials.error.too_long"
        if raw.get("consent") not in (True, "on", "true", "1", "yes"):
            errors["consent"] = "trials.error.consent"
        if errors:
            raise ValidationFailed(errors)
        return {"person": person, "group": group, "preferred": preferred, "comment": comment}

    # ---- the request --------------------------------------------------------------------

    def _matches(self, person: Mapping[str, Any]) -> tuple[Athlete | None, Athlete | None]:
        """``(same, similar)``: the athlete of the club (not deleted) with the same phone
        or e-mail and the same birth date, else ``None`` and the first athlete with that
        contact but another birth date (a brother or a sister on a parent's phone)."""
        conds = []
        if person.get("phone"):
            conds.append(Athlete.phone == person["phone"])
        if person.get("email"):
            conds.append(func.lower(Athlete.email) == str(person["email"]).lower())
        if not conds:
            return None, None
        found = list(
            self.session.scalars(
                select(Athlete)
                .where(
                    Athlete.club_id == self.link.club_id,
                    Athlete.deleted_at.is_(None),
                    or_(*conds),
                )
                .order_by(Athlete.created_at, Athlete.id)
            )
        )
        birth = person.get("birth_date")
        born = date.fromisoformat(birth) if isinstance(birth, str) else birth
        same = next((a for a in found if a.birth_date == born), None)
        if same is not None:
            return same, None
        return None, (found[0] if found else None)

    def submit(self, values: Mapping[str, Any]) -> Trial:
        """Create (or find) the athlete and the trial ``requested``, first contact today.
        The caller has checked the rate and the hidden field, and commits."""
        bind_actor(self.session, self.ctx.actor)
        person: dict[str, Any] = dict(values["person"])
        group: TrainingGroup | None = values["group"]
        svc = AthleteService(
            self.session,
            self.ctx,
            PermissionService(self.session, self.ctx.actor),
            current_storage(),
        )
        raw: dict[str, Any] = {k: v for k, v in person.items() if v}
        member_club = self.link.member_club_id or (group.member_club_id if group else None)
        if member_club:
            raw["member_club"] = member_club
        # The group's discipline only while it still exists: a removed discipline is not
        # the person's mistake and must not refuse the request.
        if (
            group is not None
            and group.discipline_id
            and svc.disciplines.by_ids([group.discipline_id])
        ):
            raw["disciplines"] = [group.discipline_id]
        # Cleaned before looking for the person, so a new and a known person get the same
        # answer for the same input.
        athlete_values = _canonical(svc, raw)
        existing, similar = self._matches(person)
        request_data: dict[str, Any] | None = None
        if existing is not None:
            athlete = existing
            request_data = {k: v for k, v in person.items() if v}
        else:
            athlete = svc.create_from(athlete_values)
            if similar is not None:
                request_data = {SIMILAR_KEY: similar.id}
        trial = Trial(
            club_id=self.link.club_id,
            athlete_id=athlete.id,
            member_club_id=self.link.member_club_id
            or (group.member_club_id if group else None)
            or athlete.member_club_id,
            group_id=group.id if group else None,
            trial_date=values["preferred"],
            source=TrialSource.PUBLIC_FORM.value,
            first_contact_on=self.ctx.today(),
            status=TrialStatus.REQUESTED.value,
            price=Decimal(int(ClubOptions(self.session, self.link.club_id).get(PRICE))),
            currency=self.settings.currency,
            note=values["comment"] or None,
            possible_duplicate=existing is not None or similar is not None,
            request_data=request_data,
            consent_at=utcnow(),
            link_id=self.link.id,
            ip_hash=hash_ip(self.settings, self.ip) if self.ip else None,
        )
        self.session.add(trial)
        self.session.flush()
        bus.publish(
            self.session,
            TrialRequested(
                club_id=self.link.club_id,
                actor_id=None,
                trial_id=trial.id,
                athlete_id=athlete.id,
                member_club_id=trial.member_club_id,
                source=trial.source,
                possible_duplicate=trial.possible_duplicate,
            ),
        )
        return trial


def _canonical(svc: AthleteService, raw: dict[str, Any]) -> dict[str, Any]:
    """The values the athletes module stores, cleaned by its own rules. The member club
    was chosen by the link, not by the person, so it skips the coach-scope check of
    ``clean`` (an anonymous sender has no clubs of their own)."""
    member_club = raw.pop("member_club", None)
    values = svc.clean(raw)
    if member_club:
        values["member_club"] = member_club
    return values


def groups_payload(groups: Sequence[GroupChoice]) -> list[dict[str, Any]]:
    return [
        {
            "id": c.group.id,
            "name": c.group.name,
            "times": [
                {"weekdays": list(days), "starts_at": start, "ends_at": end}
                for days, start, end in c.times
            ],
        }
        for c in groups
    ]


__all__ = [
    "HONEYPOT",
    "MAX_BODY",
    "PER_IP_HOUR",
    "PER_LINK_HOUR",
    "SIMILAR_KEY",
    "SUBMIT_LOCK",
    "FormInfo",
    "LinkService",
    "PublicForm",
    "RateLimited",
    "find_link",
    "groups_payload",
    "has_member_clubs",
    "hash_ip",
]
