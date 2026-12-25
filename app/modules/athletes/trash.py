"""What the athletes module puts into the administrator's trash (``app/core/trash.py``),
and the athlete's name for the records of other modules that belong to an athlete."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.events.bus import bus
from app.core.modules.registry import registry
from app.core.purge import purge_checked
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage
from app.core.trash import TrashKind, day, join, restore_row
from app.modules.athletes.extensions import MEMBER_CLUB_DATA, AthleteDocuments
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import (
    AthleteRestored,
    AthleteService,
    club_switched,
    kept_athletes,
)


def athlete_name(session: Session, athlete_id: str | None) -> str:
    """Full name of an athlete, deleted or not."""
    athlete = session.get(Athlete, athlete_id) if athlete_id else None
    return athlete.full_name if athlete is not None else ""


def _athlete(session: Session, a: Athlete) -> str:
    return join(a.full_name, day(a.birth_date))


def _restore_athlete(session: Session, ctx: ClubContext, a: Athlete) -> None:
    """The same as ``AthleteService.restore``: other modules listen to the event."""
    restore_row(session, ctx, a)
    bus.publish(
        session, AthleteRestored(club_id=ctx.club_id, actor_id=ctx.actor.user_id, athlete_id=a.id)
    )


def _service(session: Session, ctx: ClubContext) -> AthleteService:
    return AthleteService(session, ctx, PermissionService(session, ctx.actor), current_storage())


def _purge_athlete(session: Session, ctx: ClubContext, a: Athlete) -> None:
    """The same as the profile's «Видалити назавжди»: everything of the athlete goes,
    the documents of other modules with their scans too (``athlete.files``)."""
    _service(session, ctx).purge(a)


def _athlete_note(session: Session, ctx: ClubContext, a: Athlete, t: Any) -> str:
    """What goes with the athlete: the records the database removes with the card, the
    cabinet account that stays, and the documents of other modules."""
    return _note(_service(session, ctx).documents(a), t)


def _note(docs: list[AthleteDocuments], t: Any) -> str:
    return f"{t.gettext('athletes.purge_takes')} {documents_note(docs, t)}".strip()


def documents_note(docs: list[AthleteDocuments], t: Any) -> str:
    """The sentence of the deletion for good that names the documents other modules keep
    for the athlete ("medical certificates: 2, insurance policies: 1"); empty when none."""
    items = [t.gettext(d.label_key, count=d.count) for d in docs]
    return t.gettext("athletes.purge_documents", items=", ".join(items)) if items else ""


def purge_refusal(docs: list[AthleteDocuments], t: Any, kept_key: str | None = None) -> str:
    """Why the athlete cannot be deleted for good yet and what it is about: the things a
    module names, else the reason the card is kept (``AthleteService.kept_reason``)."""
    named = " ".join(
        t.gettext("athletes.purge_kept", reason=t.gettext(d.refusal_key), items=", ".join(d.names))
        for d in docs
        if d.refusal_key is not None
    )
    return named or (t.gettext(kept_key) if kept_key else "")


def _athlete_refusal(session: Session, ctx: ClubContext, a: Athlete, t: Any) -> str:
    return purge_refusal(_service(session, ctx).documents(a), t)


def _athletes_words(
    session: Session, ctx: ClubContext, rows: Sequence[Athlete], t: Any
) -> dict[str, tuple[str, str]]:
    """The note and the refusal of a page of athletes, by athlete."""
    docs = _service(session, ctx).documents_of([a.id for a in rows])
    return {i: (_note(of, t), purge_refusal(of, t)) for i, of in docs.items()}


def _athletes_kept(session: Session, ctx: ClubContext, ids: Sequence[str]) -> dict[str, str]:
    return kept_athletes(session, ctx.club_id, ids)


def _club(session: Session, c: MemberClub) -> str:
    return join(c.name, c.city)


def _restore_club(session: Session, ctx: ClubContext, c: MemberClub) -> None:
    restore_row(session, ctx, c)
    club_switched(session, ctx, c, live=True)


def _purge_club(session: Session, ctx: ClubContext, c: MemberClub) -> None:
    """With what the modules keep about the club itself (``athletes.member_club``)."""
    kept = [d for _module, d in registry.extensions(MEMBER_CLUB_DATA)]
    purge_checked(
        session,
        ctx,
        c,
        goes_with=[d.table for d in kept],
        children=[row for d in kept for row in d.rows(session, c)],
    )


KINDS = [
    TrashKind(
        "athlete",
        Athlete,
        "athletes.trash.athlete",
        _athlete,
        restore=_restore_athlete,
        purge=_purge_athlete,
        purge_note=_athlete_note,
        purge_refusal=_athlete_refusal,
        purge_kept=_athletes_kept,
        purge_words=_athletes_words,
        order=10,
    ),
    # Refused while anything of the club is still in use (its trainings, coaches, shares).
    TrashKind(
        "member_club",
        MemberClub,
        "athletes.trash.member_club",
        _club,
        restore=_restore_club,
        purge=_purge_club,
        order=15,
    ),
]
