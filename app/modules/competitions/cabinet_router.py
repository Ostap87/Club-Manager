"""Coming tournaments in the personal cabinet: the page "/my/tournaments" and the API."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.competitions.cabinet import (
    coming,
    elsewhere,
    follow,
    followed_clubs,
    other_clubs,
    requests_of,
)
from app.modules.competitions.requests import NOTE_MAX, CabinetRequests
from app.modules.competitions.schemas import (
    CabinetTournamentOut,
    FollowedClubOut,
    FollowIn,
    MyRequestOut,
    RequestIn,
)
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["competitions"])


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


@web.get("/my/tournaments", dependencies=CABINET)
def my_tournaments(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/tournaments")
    today = ctx.today()
    mine = PortalService(db, ctx).mine(today)
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    followed = followed_clubs(db, ctx)
    rows = coming(db, ctx.club_id, current.athlete, today, followed)
    return page.render(
        "competitions/my.html",
        mine=mine,
        athlete=current.athlete,
        rows=rows,
        elsewhere=elsewhere(db, ctx.club_id, current.athlete, today, rows),
        note_max=NOTE_MAX,
        others=other_clubs(db, ctx.club_id, current.athlete),
        followed=followed,
        today=today,
    )


@web.post("/my/tournaments", dependencies=CABINET)
async def my_tournaments_follow(
    request: Request, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    form = await request.form()
    follow(db, ctx, athlete, [str(v) for v in form.getlist("clubs")])
    db.commit()
    return redirect(f"/my/tournaments?a={athlete.id}", flash=("success", "common.saved"))


@web.post("/my/tournaments/{tournament_id}/request", dependencies=CABINET)
async def my_request_send(
    tournament_id: str, request: Request, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    """ "I want to take part"."""
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    url = f"/my/tournaments?a={athlete.id}"
    note = (await request.form()).get("note")
    db.rollback()  # end the reading: the request is written under a lock of its own
    try:
        CabinetRequests(db, ctx).send(athlete, tournament_id, note)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(url, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(url, flash=("success", "competitions.request.flash.sent"))


@web.post("/my/tournaments/{tournament_id}/request/withdraw", dependencies=CABINET)
def my_request_withdraw(tournament_id: str, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    url = f"/my/tournaments?a={athlete.id}"
    db.rollback()
    done = CabinetRequests(db, ctx).withdraw(athlete, tournament_id)
    db.commit()
    if not done:
        return redirect(url, flash=("info", "competitions.request.error.done"))
    return redirect(url, flash=("success", "competitions.request.flash.withdrawn"))


@api.get(
    "/my/athletes/{athlete_id}/tournaments",
    response_model=list[CabinetTournamentOut],
    dependencies=CABINET,
)
def api_my_tournaments(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[CabinetTournamentOut]:
    """Entered first, then the own club's and everybody's, then the followed clubs'."""
    today = ctx.today()
    athlete = PortalService(db, ctx).my_athlete(athlete_id, today).athlete
    return [
        CabinetTournamentOut(
            id=r.tournament.id,
            name=r.tournament.name,
            starts_on=r.tournament.starts_on,
            ends_on=r.tournament.ends_on,
            location=r.tournament.location,
            registration_deadline=r.tournament.registration_deadline,
            member_club=r.club.name if r.club is not None else None,
            entered=r.entered,
            request=r.request.status if r.request is not None else None,
            may_ask=r.may_ask,
        )
        for r in coming(db, ctx.club_id, athlete, today, followed_clubs(db, ctx))
    ]


@api.get(
    "/my/athletes/{athlete_id}/tournaments/clubs",
    response_model=list[FollowedClubOut],
    dependencies=CABINET,
)
def api_my_clubs(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[FollowedClubOut]:
    """The other clubs of the installation and which of them the account follows."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    followed = followed_clubs(db, ctx)
    return [
        FollowedClubOut(id=c.id, name=c.name, followed=c.id in followed)
        for c in other_clubs(db, ctx.club_id, athlete)
    ]


@api.put(
    "/my/athletes/{athlete_id}/tournaments/clubs",
    response_model=list[FollowedClubOut],
    dependencies=CABINET,
)
def api_my_clubs_save(
    athlete_id: str, body: FollowIn, db: DbSession, ctx: ClubCtx
) -> list[FollowedClubOut]:
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    follow(db, ctx, athlete, body.club_ids)
    db.commit()
    return api_my_clubs(athlete_id, db, ctx)


# ---- "I want to take part" --------------------------------------------------------------


@api.get(
    "/my/athletes/{athlete_id}/tournaments/requests",
    response_model=list[MyRequestOut],
    dependencies=CABINET,
)
def api_my_requests(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[MyRequestOut]:
    """The newest request per tournament: waiting, answered, or declined lately."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    return [
        MyRequestOut.model_validate(r, from_attributes=True)
        for r in requests_of(db, ctx.club_id, athlete.id).values()
    ]


@api.post(
    "/my/athletes/{athlete_id}/tournaments/{tournament_id}/request",
    response_model=MyRequestOut,
    status_code=201,
    dependencies=CABINET,
)
def api_my_request_send(
    athlete_id: str, tournament_id: str, body: RequestIn, db: DbSession, ctx: ClubCtx
) -> MyRequestOut:
    """Ask the club to enter the athlete. It enters nobody: the staff decides."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    db.rollback()
    row = CabinetRequests(db, ctx).send(athlete, tournament_id, body.note)
    db.commit()
    return MyRequestOut.model_validate(row, from_attributes=True)


@api.delete(
    "/my/athletes/{athlete_id}/tournaments/{tournament_id}/request",
    status_code=204,
    dependencies=CABINET,
)
def api_my_request_withdraw(
    athlete_id: str, tournament_id: str, db: DbSession, ctx: ClubCtx
) -> Response:
    """Take the waiting request back."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    db.rollback()
    CabinetRequests(db, ctx).withdraw(athlete, tournament_id)
    db.commit()
    return Response(status_code=204)
