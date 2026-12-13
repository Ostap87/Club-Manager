"""The bot's answer to ``/events``: the club's competitions of the next months.

Plain text built from the database without a signed-in user, so it holds only what the
chat's setting allows: names, dates and places of competitions (``events``) and, with
``people``, the athletes who are going, limited to athletes with a publication consent.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.i18n import Translator
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.models import Athlete
from app.modules.telegram_hub.models import ScheduleMode

DEFAULT_MONTHS = 3
MAX_MONTHS = 6
MAX_EVENTS = 25
MAX_NAMES = 30
TEXT_LIMIT = 3900


def months_arg(arg: str) -> int:
    """``/events 2`` asks for two months; anything else means the default."""
    value = arg.strip().split(" ", 1)[0]
    if value.isdigit() and 1 <= int(value) <= MAX_MONTHS:
        return int(value)
    return DEFAULT_MONTHS


def local_today(now: datetime) -> date:
    try:
        return now.astimezone(ZoneInfo(get_settings().timezone)).date()
    except Exception:
        return now.date()


def _on(session: Session, club_id: str, module: str) -> bool:
    return module in registry and ModuleAccess(session, club_id).is_enabled(module)


def _period(start: date, end: date | None) -> str:
    text = start.strftime("%d.%m.%Y")
    if end and end != start:
        text += " \u2013 " + end.strftime("%d.%m.%Y")
    return text


def _going(session: Session, club_id: str, tournament_ids: list[str]) -> dict[str, set[str]]:
    """Athlete ids per tournament: registrations and members of its teams."""
    from app.modules.competitions.models import Registration, RegistrationStatus

    going: dict[str, set[str]] = {tid: set() for tid in tournament_ids}
    for tid, aid in session.execute(
        select(Registration.tournament_id, Registration.athlete_id).where(
            Registration.club_id == club_id,
            Registration.tournament_id.in_(tournament_ids),
            Registration.deleted_at.is_(None),
            Registration.status != RegistrationStatus.WITHDRAWN.value,
        )
    ):
        going[tid].add(aid)
    if _on(session, club_id, "teams"):
        from app.modules.teams.models import MemberStatus, Team, TeamMember, TeamStatus

        for tid, aid in session.execute(
            select(Team.tournament_id, TeamMember.athlete_id)
            .join(TeamMember, TeamMember.team_id == Team.id)
            .where(
                Team.club_id == club_id,
                Team.tournament_id.in_(tournament_ids),
                Team.deleted_at.is_(None),
                Team.status.not_in((TeamStatus.DRAFT.value, TeamStatus.CANCELLED.value)),
                TeamMember.deleted_at.is_(None),
                TeamMember.status.not_in(
                    (MemberStatus.DECLINED.value, MemberStatus.WITHDRAWN.value)
                ),
            )
        ):
            going[tid].add(aid)
    return going


def events_text(
    session: Session, club_id: str, mode: str, t: Translator, today: date, months: int
) -> str:
    months = min(max(months, 1), MAX_MONTHS)
    if mode == ScheduleMode.OFF.value or not _on(session, club_id, "competitions"):
        return t.gettext("telegram_hub.bot.events_off")
    from app.modules.competitions.models import Tournament

    until = today + timedelta(days=31 * months)
    rows = list(
        session.scalars(
            select(Tournament)
            .where(
                Tournament.club_id == club_id,
                Tournament.deleted_at.is_(None),
                Tournament.starts_on <= until,
            )
            .order_by(Tournament.starts_on, Tournament.name)
        )
    )
    rows = [r for r in rows if (r.ends_on or r.starts_on) >= today][:MAX_EVENTS]
    if not rows:
        return t.gettext("telegram_hub.bot.events_empty", months=months)
    names: dict[str, str] = {}
    going: dict[str, set[str]] = {}
    if mode == ScheduleMode.PEOPLE.value:
        going = _going(session, club_id, [r.id for r in rows])
        ids = set().union(*going.values()) if going else set()
        if ids:
            for a in session.scalars(
                select(Athlete).where(
                    Athlete.club_id == club_id,
                    Athlete.id.in_(ids),
                    Athlete.deleted_at.is_(None),
                    Athlete.consent_given.is_(True),
                )
            ):
                names[a.id] = a.short_name
    lines = [t.gettext("telegram_hub.bot.events_head", months=months), ""]
    for r in rows:
        line = f"\u2022 {_period(r.starts_on, r.ends_on)} \u2014 {r.name}"
        if r.location:
            line += f", {r.location}"
        lines.append(line)
        athletes = going.get(r.id) or set()
        if athletes:
            shown = sorted(names[a] for a in athletes if a in names)
            hidden = len(athletes) - len(shown) + max(len(shown) - MAX_NAMES, 0)
            shown = shown[:MAX_NAMES]
            if shown:
                text = t.gettext("telegram_hub.bot.events_going", names=", ".join(shown))
                if hidden:
                    text += " " + t.gettext("telegram_hub.bot.events_more", count=hidden)
            else:
                text = t.gettext("telegram_hub.bot.events_count", count=len(athletes))
            lines.append("  " + text)
    text = "\n".join(lines)
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1].rstrip() + "\u2026"
