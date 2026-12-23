"""Coming tournaments in the personal cabinet: the page "/my/tournaments" and the API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession
from app.core.models import Role
from app.core.web.templating import PageDep, redirect
from app.modules.competitions.cabinet import coming, follow, followed_clubs, other_clubs
from app.modules.competitions.schemas import CabinetTournamentOut, FollowedClubOut, FollowIn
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
    current = next((m for m in mine if m.athlete.id == a), mine[0] if mine else None)
    if current is None:
        return redirect("/my")
    followed = followed_clubs(db, ctx)
    return page.render(
        "competitions/my.html",
        mine=mine,
        athlete=current.athlete,
        rows=coming(db, ctx.club_id, current.athlete, today, followed),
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
