"""Insurance service: policies, status badges and the tournament registration check."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.core.storage import Storage, new_key, put_for_row
from app.core.storage.images import document
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import Cleaner, RecordService, Saved
from app.modules.competitions.models import Tournament
from app.modules.competitions.service import (
    Entry,
    RegistrationWarning,
    TournamentService,
    Warnings,
    kept_tournament,
)
from app.modules.insurance.models import InsurancePolicy

INSURANCE = "athlete.insurance"
EXPIRING_DAYS = 30
WARNING_MISSING = "insurance.warning.missing"
WARNING_DATES = "insurance.warning.dates"


class InsuranceStatus(StrEnum):
    VALID = "valid"
    EXPIRING = "expiring"
    EXPIRED = "expired"
    UPCOMING = "upcoming"  # starts in the future
    NONE = "none"
    DATES = "dates"  # bought for a tournament whose days it does not cover


STATUS_BADGE = {
    InsuranceStatus.VALID: "badge-success",
    InsuranceStatus.EXPIRING: "badge-warning",
    InsuranceStatus.EXPIRED: "badge-danger",
    InsuranceStatus.UPCOMING: "badge-accent",
    InsuranceStatus.NONE: "badge-muted",
    InsuranceStatus.DATES: "badge-warning",
}


def policy_status(p: InsurancePolicy, today: date) -> InsuranceStatus:
    if dates_to_check(p, today):
        return InsuranceStatus.DATES
    if p.valid_until < today:
        return InsuranceStatus.EXPIRED
    if p.valid_from is not None and p.valid_from > today:
        return InsuranceStatus.UPCOMING
    if p.valid_until <= today + timedelta(days=EXPIRING_DAYS):
        return InsuranceStatus.EXPIRING
    return InsuranceStatus.VALID


def athlete_status(
    policies: Iterable[InsurancePolicy], today: date
) -> tuple[InsuranceStatus, InsurancePolicy | None]:
    """Overall status from *general* policies (those not bought for one tournament).

    The policy that covers today and lasts longest wins; otherwise the next upcoming
    one; otherwise the most recently expired one.
    """
    general = [p for p in policies if p.general]
    if not general:
        return InsuranceStatus.NONE, None
    by_status: dict[InsuranceStatus, list[InsurancePolicy]] = {}
    for p in general:
        by_status.setdefault(policy_status(p, today), []).append(p)
    for status in (InsuranceStatus.VALID, InsuranceStatus.EXPIRING):
        if status in by_status:
            best = max(
                by_status.get(InsuranceStatus.VALID, []) + by_status.get(status, []),
                key=lambda p: p.valid_until,
            )
            return policy_status(best, today), best
    if InsuranceStatus.UPCOMING in by_status:
        nxt = min(by_status[InsuranceStatus.UPCOMING], key=lambda p: p.valid_from or p.valid_until)
        return InsuranceStatus.UPCOMING, nxt
    last = max(by_status[InsuranceStatus.EXPIRED], key=lambda p: p.valid_until)
    return InsuranceStatus.EXPIRED, last


def counts_at(p: InsurancePolicy, t: Tournament) -> bool:
    """Valid on all days of the tournament, and a general one or bought for it. One bought
    for another tournament insures nobody here, whatever its dates."""
    return (p.general or p.tournament_id == t.id) and p.covers(t.starts_on, t.last_day)


def dates_conflict(p: InsurancePolicy, t: Tournament) -> bool:
    """Bought for this tournament, but not valid on all its days: a slip of the pen, or the
    tournament was moved. Somebody has to look at the document. A policy without a first
    day conflicts only by its last one."""
    return p.tournament_id == t.id and not p.covers(t.starts_on, t.last_day)


def dates_to_check(p: InsurancePolicy, today: date) -> bool:
    """The same of a policy by itself, while its tournament is still ahead or going on."""
    if p.tournament_id is None or p.tournament is None:
        return False
    t = p.tournament
    return t.deleted_at is None and t.last_day >= today and dates_conflict(p, t)


def compared(p: InsurancePolicy, t: Tournament) -> tuple[str, dict[str, str]]:
    """The dates of a policy beside those of its tournament: the i18n key and its values."""

    def days(start: date | None, end: date) -> str:
        last = f"{end:%d.%m.%Y}"
        return last if start in (None, end) else f"{start:%d.%m.%Y} \u2013 {last}"

    key = "insurance.dates" if p.valid_from is not None else "insurance.dates_until"
    return key, {
        "policy": days(p.valid_from, p.valid_until),
        "tournament": days(t.starts_on, t.last_day),
    }


def own_dates(p: InsurancePolicy) -> tuple[str, dict[str, str]]:
    """``compared`` without the days of the tournament, for whoever must not see them."""
    key, dates = compared(p, p.tournament)
    return f"{key}_own", {"policy": dates["policy"]}


def covered_for(policies: Iterable[InsurancePolicy], t: Tournament) -> bool:
    """True when some policy counts at this tournament."""
    return any(counts_at(p, t) for p in policies)


def policies_by_athlete(
    session: Session, ctx: ClubContext, athlete_ids: Sequence[str]
) -> dict[str, list[InsurancePolicy]]:
    out: dict[str, list[InsurancePolicy]] = {}
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        for p in session.scalars(
            select(InsurancePolicy).where(
                InsurancePolicy.club_id == ctx.club_id,
                InsurancePolicy.deleted_at.is_(None),
                InsurancePolicy.athlete_id.in_(ids[i : i + 500]),
            )
        ):
            out.setdefault(p.athlete_id, []).append(p)
    return out


class InsuranceService(RecordService[InsurancePolicy]):
    model = InsurancePolicy
    resource = INSURANCE
    entity_type = "insurance_policy"
    fields = ("provider", "policy_number", "valid_from", "valid_until", "tournament_id", "notes")
    order_by = (InsurancePolicy.valid_until.desc(), InsurancePolicy.created_at.desc())

    def tournaments(self) -> list[Tournament]:
        return TournamentService(self.session, self.ctx, self.perms).list()

    def from_first_day(self, raw: Mapping[str, Any]) -> Mapping[str, Any]:
        """A policy for a tournament with no first day entered begins with it. For a new
        policy or another tournament: an old one is not moved together with its own."""
        first = {t.id: t.starts_on for t in self.tournaments()}.get(raw.get("tournament_id") or "")
        if first is None or str(raw.get("valid_from") or "").strip():
            return raw
        return {**raw, "valid_from": first.isoformat()}

    def create(self, athlete: Athlete, raw: Mapping[str, Any]) -> Saved[InsurancePolicy]:
        return super().create(athlete, self.from_first_day(raw))

    def update(self, obj: InsurancePolicy, raw: Mapping[str, Any]) -> Saved[InsurancePolicy]:
        if raw.get("tournament_id") != obj.tournament_id:
            raw = self.from_first_day(raw)
        return super().update(obj, raw)

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "insurance")
        tournaments = {t.id: t for t in self.tournaments()}
        kept = kept_tournament(self.session, InsurancePolicy, athlete, raw)
        if kept is not None:
            tournaments[kept.id] = kept
        tid = c.choice("tournament_id", set(tournaments))
        t = tournaments.get(tid) if tid else None
        values = {
            "provider": c.text("provider", 200, required=True),
            "policy_number": c.text("policy_number", 80),
            "valid_from": c.day("valid_from"),
            "valid_until": c.day("valid_until") or (t.last_day if t else None),
            "tournament_id": tid,
            "notes": c.long_text("notes", 2000),
        }
        if values["valid_until"] is None:
            c.error("valid_until", "athletes.error.required")
        start, end = values["valid_from"], values["valid_until"]
        if start and end and end < start:
            c.error("valid_until", "insurance.error.until_before_from")
        c.done()
        return values

    def apply_update(
        self, obj: InsurancePolicy, athlete: Athlete, values: Mapping[str, Any]
    ) -> InsurancePolicy:
        """A policy of a tournament that is gone for good stays one for that tournament until
        another one is chosen: an empty choice does not make it a general one."""
        if values.get("tournament_id"):
            values = {**values, "event_name": None}
        saved = super().apply_update(obj, athlete, values)
        self.session.expire(saved, ["tournament"])  # another one: its days are compared
        return saved

    def can_upload(self) -> bool:
        """Scans are files, which the propose flow does not carry: direct write only."""
        return self.decision("update") == Decision.ALLOW

    def attach_scan(
        self, obj: InsurancePolicy, data: bytes, storage: Storage, *, max_mb: int
    ) -> InsurancePolicy:
        self.perms.require(f"{self.resource}.update")
        self.athletes.get(obj.athlete_id)
        content, ext = document(data, max_mb=max_mb, field="scan")
        key = new_key(self.ctx.club_id, "insurance", ext)
        put_for_row(self.session, storage, key, content)
        # The previous scan stays on disk: restorable from the audit trail and backups.
        self.repo.update(obj, {"scan_key": key})
        self.session.flush()
        return obj


def insurance_service(session: Session, ctx: ClubContext) -> InsuranceService:
    return InsuranceService(session, ctx, PermissionService(session, ctx.actor))


def registration_check(session: Session, ctx: ClubContext, entries: Sequence[Entry]) -> Warnings:
    policies = policies_by_athlete(session, ctx, list({a.id for a, _t in entries}))
    out: Warnings = {}
    for a, t in entries:
        own = policies.get(a.id, [])
        if not covered_for(own, t):
            out[a.id, t.id] = [_warning(own, t)]
    return out


def _warning(policies: Sequence[InsurancePolicy], t: Tournament) -> RegistrationWarning:
    """Nobody insured, or a policy for this very tournament with other dates."""
    doubtful = [p for p in policies if dates_conflict(p, t)]
    if not doubtful:
        return RegistrationWarning(WARNING_MISSING)
    return RegistrationWarning(
        WARNING_DATES, *compared(max(doubtful, key=lambda p: p.valid_until), t)
    )


def tournament_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    if not value:
        return ""
    t = session.get(Tournament, value)
    return f"{t.name} ({t.starts_on.strftime('%d.%m.%Y')})" if t else str(value)
