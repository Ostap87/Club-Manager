"""Restrictions: profile section, "back in training", dashboard widget and API."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession
from app.core.context import ClubContext
from app.core.web.release import APIRouter
from app.core.web.templating import redirect
from app.modules.athletes.models import Athlete
from app.modules.athletes.record_routes import mount_record_routes
from app.modules.athletes.schemas import ProposalOut
from app.modules.athletes.service import CORE
from app.modules.restrictions.models import Restriction
from app.modules.restrictions.schemas import ActiveRestrictionOut, RestrictionIn, RestrictionOut
from app.modules.restrictions.service import (
    LEVEL_COLOR,
    LEVELS,
    RESTRICTION,
    restriction_service,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["restrictions"])

ANCHOR = "restrictions"
WIDGET_LIMIT = 6


def _out(r: Restriction, today: date) -> Mapping[str, Any]:
    return {
        "id": r.id,
        "athlete_id": r.athlete_id,
        "title": r.title,
        "level": r.level,
        "since": r.since,
        "until": r.until,
        "closed_on": r.closed_on,
        "note": r.note,
        "active": r.active_on(today),
    }


# ---- profile section and widget -------------------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = restriction_service(session, ctx)
    today = ctx.today()
    rows = svc.for_athlete(athlete)
    return {
        "active": [r for r in rows if r.active_on(today)],
        "past": [r for r in rows if not r.active_on(today)],
        "levels": LEVELS,
        "colors": LEVEL_COLOR,
        "today": today,
        "decision": svc.decision("create").value,
        "edit_decision": svc.decision("update").value,
    }


def widget_context(session: Session, ctx: ClubContext) -> dict[str, Any]:
    rows = restriction_service(session, ctx).active_now()
    if not rows:  # nobody is restricted: no block on the dashboard
        return {}
    return {"rows": rows[:WIDGET_LIMIT], "total": len(rows), "colors": LEVEL_COLOR}


def home_restricted(session: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """Athletes with an injury or a restriction today, each once (home page). The name
    leads to the profile for those who may open profiles."""
    svc = restriction_service(session, ctx)
    profiles = svc.perms.can_read(CORE)
    people: dict[str, tuple[str, str | None]] = {}
    for _r, a in svc.active_now():  # the most severe first
        link = f"/athletes/{a.id}?tab=health#restrictions" if profiles else None
        people.setdefault(a.id, (a.short_name, link))
    return list(people.values())


# ---- "back in training" ---------------------------------------------------------------


@web.post("/athletes/{athlete_id}/restrictions/{record_id}/close")
def restriction_web_close(athlete_id: str, record_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    svc = restriction_service(db, ctx)
    a = svc.athlete(athlete_id)
    saved = svc.close(svc.get(record_id, a))
    db.commit()
    key = "athletes.flash.proposed" if saved.proposed else "restrictions.flash.closed"
    kind = "info" if saved.proposed else "success"
    return redirect(f"/athletes/{a.id}#{ANCHOR}", flash=(kind, key))


@web.post("/athletes/{athlete_id}/restrictions/{record_id}/reopen")
def restriction_web_reopen(
    athlete_id: str, record_id: str, db: DbSession, ctx: ClubCtx
) -> Response:
    """Undo "back in training"."""
    svc = restriction_service(db, ctx)
    a = svc.athlete(athlete_id)
    saved = svc.reopen(svc.get(record_id, a))
    db.commit()
    key = "athletes.flash.proposed" if saved.proposed else "restrictions.flash.saved"
    kind = "info" if saved.proposed else "success"
    return redirect(f"/athletes/{a.id}#{ANCHOR}", flash=(kind, key))


@api.post(
    "/athletes/{athlete_id}/restrictions/{record_id}/close",
    response_model=RestrictionOut,
    responses={202: {"model": ProposalOut}},
)
def restriction_api_close(athlete_id: str, record_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    """End the restriction today (one that is already over stays as it is). A coach with
    the propose level gets 202. To undo, PATCH ``closed_on: null``."""
    svc = restriction_service(db, ctx)
    a = svc.athlete(athlete_id)
    saved = svc.close(svc.get(record_id, a))
    db.commit()
    if saved.change is not None:
        body = ProposalOut(
            change_id=saved.change.id,
            status=saved.change.status,
            applied=[],
            proposed=["closed_on"],
            athlete_id=a.id,
        )
        return JSONResponse(body.model_dump(mode="json"), status_code=202)
    data = RestrictionOut.model_validate(_out(saved.record, ctx.today())).model_dump(mode="json")  # type: ignore[arg-type]
    return JSONResponse(data)


@api.get("/restrictions/active", response_model=list[ActiveRestrictionOut])
def restrictions_api_active(db: DbSession, ctx: ClubCtx) -> list[ActiveRestrictionOut]:
    """Who is injured or restricted right now, among the athletes the user may see."""
    svc = restriction_service(db, ctx)
    svc.perms.require(f"{RESTRICTION}.read")
    today = ctx.today()
    return [
        ActiveRestrictionOut.model_validate({**_out(r, today), "athlete_name": a.full_name})
        for r, a in svc.active_now()
    ]


mount_record_routes(
    web,
    api,
    path="restrictions",
    factory=restriction_service,
    anchor=ANCHOR,
    flash_prefix="restrictions",
    schema_in=RestrictionIn,
    schema_out=RestrictionOut,
    out=_out,
    tag="restrictions",
)
