"""Restrictions service: records per athlete, the active one, flags for lists."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import AthleteFlag, HeaderBadge
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import Cleaner, RecordService, Saved
from app.modules.restrictions.models import Restriction

RESTRICTION = "athlete.restriction"
NO_TRAINING = "no_training"
LEVELS = ("limited", NO_TRAINING)
LEVEL_COLOR = {"limited": "amber", "no_training": "rose"}


class RestrictionService(RecordService[Restriction]):
    model = Restriction
    resource = RESTRICTION
    entity_type = "restriction"
    fields = ("title", "level", "since", "until", "closed_on", "note")
    order_by = (Restriction.since.desc(), Restriction.created_at.desc())

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "restrictions")
        values = {
            "title": c.text("title", 200, required=True),
            "level": c.choice("level", LEVELS) or "limited",
            "since": c.day("since", required="since" in raw) or self.ctx.today(),
            "until": c.day("until"),
            "closed_on": c.day("closed_on"),
            "note": c.long_text("note", 2000),
        }
        since = values["since"]
        if values["until"] and values["until"] < since:
            c.error("until", "restrictions.error.until_before_since")
        if values["closed_on"] and values["closed_on"] < since:
            c.error("closed_on", "restrictions.error.closed_before_since")
        c.done()
        return values

    def close(self, obj: Restriction, day: date | None = None) -> Saved[Restriction]:
        """The athlete is back: the restriction ends today (or on ``day``)."""
        day = day or self.ctx.today()
        if not obj.active_on(day):  # already over: keep the date it ended on
            return Saved(obj)
        return self.update(obj, {**self.snapshot(obj), "closed_on": day.isoformat()})

    def reopen(self, obj: Restriction) -> Saved[Restriction]:
        """Undo "back in training" (pressed by mistake)."""
        if obj.closed_on is None:
            return Saved(obj)
        return self.update(obj, {**self.snapshot(obj), "closed_on": None})

    def active_now(self) -> list[tuple[Restriction, Athlete]]:
        """Active restrictions of the athletes the actor may see: those who do not train
        first, then by name."""
        rows = list(self.repo.list(self.repo.query().where(*_active_filter(self.ctx.today()))))
        ids = list({r.athlete_id for r in rows})
        athletes: dict[str, Athlete] = {}
        for i in range(0, len(ids), 500):
            stmt = self.athletes.query().where(Athlete.id.in_(ids[i : i + 500]))
            athletes.update({a.id: a for a in self.athletes.list(stmt)})
        out = [(r, athletes[r.athlete_id]) for r in rows if r.athlete_id in athletes]
        out.sort(key=lambda x: (-_rank(x[0])[0], x[1].sort_name))
        return out


def _active_filter(today: date) -> tuple[Any, ...]:
    return (
        Restriction.since <= today,
        or_(Restriction.closed_on.is_(None), Restriction.closed_on > today),
        or_(Restriction.until.is_(None), Restriction.until >= today),
    )


def restriction_service(session: Session, ctx: ClubContext) -> RestrictionService:
    return RestrictionService(session, ctx, PermissionService(session, ctx.actor))


def active_by_athlete(
    session: Session, ctx: ClubContext, athlete_ids: Sequence[str], today: date | None = None
) -> dict[str, Restriction]:
    """The active restriction of each athlete (the most severe, then the longest)."""
    today = today or ctx.today()
    out: dict[str, Restriction] = {}
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        rows = session.scalars(
            select(Restriction).where(
                Restriction.club_id == ctx.club_id,
                Restriction.deleted_at.is_(None),
                Restriction.athlete_id.in_(ids[i : i + 500]),
                *_active_filter(today),
            )
        )
        for r in rows:
            best = out.get(r.athlete_id)
            if best is None or _rank(r) > _rank(best):
                out[r.athlete_id] = r
    return out


def _rank(r: Restriction) -> tuple[int, date]:
    return (LEVELS.index(r.level) if r.level in LEVELS else 0, r.until or date.max)


def short_label(r: Restriction, t: Translator) -> str:
    """ "No training until 20.12" / "Limited"."""
    label = t.gettext(f"restrictions.level.{r.level}")
    if r.until is not None:
        return t.gettext("restrictions.flag.until", level=label, date=r.until.strftime("%d.%m"))
    return label


def list_flags(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Translator, day: date
) -> dict[str, list[AthleteFlag]]:
    return {
        athlete_id: [AthleteFlag(short_label(r, t), LEVEL_COLOR.get(r.level, "amber"), r.title)]
        for athlete_id, r in active_by_athlete(session, ctx, athlete_ids, day).items()
    }


def not_training(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Translator, day: date
) -> dict[str, list[AthleteFlag]]:
    """Only those who may not train at all: whoever trains with limits is at the training."""
    return {
        athlete_id: [AthleteFlag(short_label(r, t), LEVEL_COLOR.get(r.level, "amber"), r.title)]
        for athlete_id, r in active_by_athlete(session, ctx, athlete_ids, day).items()
        if r.level == NO_TRAINING
    }


def expected_since(
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, today: date
) -> dict[str, date]:
    """``athlete.expected``: the day after the last restriction, tomorrow while there is one.
    Also a restriction that lets the athlete train with limits: the club knows about it."""
    out: dict[str, date] = {}
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        rows = session.execute(
            select(
                Restriction.athlete_id,
                Restriction.since,
                Restriction.until,
                Restriction.closed_on,
            ).where(
                Restriction.club_id == club_id,
                Restriction.deleted_at.is_(None),
                Restriction.athlete_id.in_(ids[i : i + 500]),
                Restriction.since <= today,
                or_(Restriction.until.is_(None), Restriction.until >= first),
                or_(Restriction.closed_on.is_(None), Restriction.closed_on > first),
            )
        )
        for athlete_id, since, until, closed_on in rows:
            tomorrow = today + timedelta(days=1)
            free = min(
                tomorrow, closed_on or tomorrow, until + timedelta(days=1) if until else tomorrow
            )
            if free > since:
                out[athlete_id] = max(out.get(athlete_id, free), free)
    return out


def header_badges(session: Session, ctx: ClubContext, athlete: Athlete) -> list[HeaderBadge]:
    from app.core.config import get_settings
    from app.core.i18n import get_translator

    r = active_by_athlete(session, ctx, [athlete.id]).get(athlete.id)
    if r is None:
        return []
    t = get_translator(get_settings().default_locale)
    return [HeaderBadge(short_label(r, t), LEVEL_COLOR.get(r.level, "amber"), title=r.title)]


def level_label(session: Session, ctx: ClubContext, value: Any, t: Translator) -> str:
    return t.gettext(f"restrictions.level.{value}")
