"""Answering the requests to take part in a tournament: the forms on the tournament's page
and the API of the staff. The family's side is in ``cabinet_router.py``."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.errors import ValidationFailed
from app.core.web.release import APIRouter
from app.core.web.templating import redirect
from app.modules.competitions.requests import Asked, StaffRequests
from app.modules.competitions.router import _registration_out
from app.modules.competitions.schemas import (
    RegistrationOut,
    RequestApproveIn,
    RequestDeclineIn,
    TournamentRequestOut,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["competitions"])


@web.post("/tournaments/{tournament_id}/requests/{request_id}/{verdict}")
async def request_decide(
    tournament_id: str,
    request_id: str,
    verdict: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    if verdict not in ("approve", "decline"):
        raise HTTPException(status_code=404)
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    svc = StaffRequests(db, ctx, perms)
    svc.require()
    db.rollback()  # end the reading: the answer is written under a lock of its own
    back = f"/tournaments/{tournament_id}#requests"
    try:
        if verdict == "approve":
            svc.approve(request_id, form)
        else:
            svc.decline(request_id, form.get("decision_note"))
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    done = "approved" if verdict == "approve" else "declined"
    return redirect(
        f"/tournaments/{tournament_id}", flash=("success", f"competitions.request.flash.{done}")
    )


def _out(w: Asked) -> TournamentRequestOut:
    return TournamentRequestOut(
        id=w.request.id,
        athlete_id=w.athlete.id,
        athlete_name=w.athlete.full_name,
        tournament_id=w.tournament.id,
        tournament=w.tournament.name,
        starts_on=w.tournament.starts_on,
        author_name=w.request.author_name,
        note=w.request.note,
        created_at=w.request.created_at,
        can_approve=w.problem is None,
    )


@api.get("/tournament-requests", response_model=list[TournamentRequestOut])
def api_requests(
    db: DbSession, ctx: ClubCtx, perms: Perms, tournament_id: str | None = None
) -> list[TournamentRequestOut]:
    """Requests of the cabinets that wait for an answer, the nearest tournament first."""
    svc = StaffRequests(db, ctx, perms)
    svc.require()
    return [_out(w) for w in svc.waiting(tournament_id=tournament_id)]


@api.post(
    "/tournament-requests/{request_id}/approve", response_model=RegistrationOut, status_code=201
)
def api_request_approve(
    request_id: str, body: RequestApproveIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> RegistrationOut:
    """Put the athlete on the club's list for the tournament. It does not enter them with
    the organiser."""
    svc = StaffRequests(db, ctx, perms)
    svc.require()
    db.rollback()
    entry = svc.approve(request_id, body.model_dump())
    db.commit()
    return RegistrationOut(**_registration_out(entry))


@api.post("/tournament-requests/{request_id}/decline", status_code=204)
def api_request_decline(
    request_id: str, body: RequestDeclineIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Decline with a reason the family will read."""
    svc = StaffRequests(db, ctx, perms)
    svc.require()
    db.rollback()
    svc.decline(request_id, body.note)
    db.commit()
    return Response(status_code=204)
