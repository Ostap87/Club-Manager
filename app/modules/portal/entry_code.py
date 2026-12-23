"""The code for the entrance, at hand on every page of the personal cabinet: a button
beside the club's mark opens it on the whole screen of a phone, and once the entrance
device (or the coach's phone) has read it, the page says so and folds it.

The codes are attendance's (``athlete.entry_code``); the portal knows whose cabinet it is.
They are in the page itself, so the code opens at once and without a connection. While it
is open the page asks ``GET /my/entry-code/scans`` every moment or so."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.i18n import Translator
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.extensions import ENTRY_CODE, EntryCode
from app.modules.portal.service import PortalService

# An older scan has nothing to tell a page that has just shown the code.
RECENT = timedelta(minutes=10)


def _source(session: Session, club_id: str) -> EntryCode | None:
    access = ModuleAccess(session, club_id)
    for module, item in registry.extensions(ENTRY_CODE):
        if isinstance(item, EntryCode) and access.is_enabled(module, Role.ATHLETE):
            return item
    return None


def make(session: Session, ctx: ClubContext, today: date) -> None:
    """See that every athlete of the account has a code. The first page of the cabinet does
    it: the panel is drawn on pages that may be in the middle of a write, and only reads."""
    source = _source(session, ctx.club_id)
    if source is not None:
        for m in PortalService(session, ctx).mine(today):
            source.code(session, ctx.club_id, m.athlete, True)


def panel(session: Session, ctx: ClubContext) -> dict[str, Any] | None:
    source = _source(session, ctx.club_id)
    if source is None:
        return None
    codes = []
    for m in PortalService(session, ctx).mine(ctx.today()):
        drawn = source.code(session, ctx.club_id, m.athlete, False)
        if drawn is not None:
            codes.append({"athlete": m.athlete, **drawn})
    return {"codes": codes} if codes else None


def scans(session: Session, ctx: ClubContext, t: Translator) -> list[dict[str, Any]]:
    """The recent scans of the account's own athletes. ``age`` in seconds, not the moment:
    the clock of a phone may be wrong."""
    source = _source(session, ctx.club_id)
    ids = [m.athlete.id for m in PortalService(session, ctx).mine(ctx.today())]
    if source is None or not ids:
        return []
    now = utcnow()
    return [
        {
            "athlete": athlete_id,
            "age": max(0.0, (now - scan["at"]).total_seconds()),
            **{k: scan[k] for k in ("result", "tone", "message", "training", "notice")},
        }
        for athlete_id, scan in source.scans(session, ctx.club_id, ids, t).items()
        if now - scan["at"] <= RECENT
    ]
