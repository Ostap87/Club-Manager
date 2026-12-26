"""Polls: the results for the staff ("/polls/{id}"), the cabinet's page ("/my/polls") and
the API of both. A poll is made in the window of a broadcast."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, multi_params
from app.core.i18n import Translator
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.core.search import matches, words
from app.core.watch import count_export
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.extensions import PortalBrief
from app.modules.athletes.models import Athlete
from app.modules.broadcast.engine import RESOURCE
from app.modules.broadcast.service import CREATE
from app.modules.polls.models import Poll, PollChannel
from app.modules.polls.results import to_csv
from app.modules.polls.schemas import (
    AnswerOut,
    MyPollOut,
    OptionOut,
    PollOut,
    ResultsOut,
    VoteIn,
    WaitingOut,
)
from app.modules.polls.service import MyPoll, PollService, polls_of, waiting_for
from app.modules.polls.voting import aware, cast_vote, is_open
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on

EXPORT = f"{RESOURCE}.export"

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["polls"])


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


# ---- the staff ------------------------------------------------------------------------------


@web.get("/polls")
def polls_page() -> Response:
    """Polls have no list of their own: they are made and found among the broadcasts."""
    return redirect("/broadcasts")


def _people_bar(page: Page, poll_id: str) -> FilterBar:
    t = page.t
    answered = (
        Option("yes", t.gettext("polls.filter.answered")),
        Option("no", t.gettext("polls.filter.waiting")),
    )
    return FilterBar(
        "poll-results",
        f"/polls/{poll_id}",
        [Field("answer", t.gettext("polls.filter.answer"), "choice", answered, QUICK)],
        multi_params(page.request.query_params.multi_items()),
        t,
        t.gettext("polls.filter.person"),
    )


@web.get("/polls/{poll_id}")
def results_page(
    poll_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = PollService(db, ctx, perms)
    poll, b = svc.get(poll_id)
    r = svc.results(poll, b)
    # An anonymous poll has no filters at all: in a small group even the number of those
    # found would tell who has answered.
    bar = None if poll.anonymous or r.hidden else _people_bar(page, poll.id)
    answers, waiting = r.answers, r.waiting
    if bar is not None and bar.q:
        terms = words(bar.q)
        answers = [a for a in answers if terms and matches(terms, a.athlete)]
        waiting = [w for w in waiting if terms and matches(terms, w[1])]
    return page.render(
        "polls/results.html",
        poll=poll,
        broadcast=b,
        r=r,
        bar=bar,
        answers=answers,
        waiting=waiting,
        open=is_open(poll),
        can_close=svc.can_close(poll),
        can_export=perms.can(EXPORT),
    )


def _csv(
    poll_id: str, page: Page, db: Session, ctx: ClubContext, perms: PermissionService
) -> Response:
    """The file needs the right to export broadcasts, not only to read them."""
    svc = PollService(db, ctx, perms)
    poll, b = svc.get(poll_id)
    perms.require(EXPORT)
    results = svc.results(poll, b)
    body = to_csv(poll, results, page.t, page.fmt_dt)
    # An anonymous poll names nobody: no people leave with its file.
    people = len({a.athlete_id for a in results.answers})
    record(db, "export", "poll", poll.id, summary=f"poll results people={people}")
    count_export(db, people)
    db.commit()
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="poll-{poll.id}.csv"'},
    )


@web.get("/polls/{poll_id}/results.csv")
def results_csv(
    poll_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, _confirmed: Confirmed
) -> Response:
    return _csv(poll_id, page, db, ctx, perms)


@web.post("/polls/{poll_id}/close")
def close_page(poll_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(CREATE)
    svc = PollService(db, ctx, perms)
    poll, _b = svc.get(poll_id)
    svc.close(poll)
    db.commit()
    return redirect(f"/polls/{poll_id}", flash=("success", "polls.flash.closed"))


# ---- the cabinet ------------------------------------------------------------------------------


def _cabinet_page(
    page: Page, db: Session, ctx: ClubContext, a: str, errors: dict[str, str] | None = None
) -> Response:
    mine = PortalService(db, ctx).mine(ctx.today())
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    polls = {m.athlete.id: polls_of(db, ctx.club_id, m.athlete.id) for m in mine}
    return page.render(
        "polls/my.html",
        status_code=422 if errors else 200,
        mine=mine,
        athlete=current.athlete,
        polls=polls[current.athlete.id],
        waiting={i: len(waiting_for(p)) for i, p in polls.items()},
        errors=errors or {},
    )


@web.get("/my/polls", dependencies=CABINET)
def my_page(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/broadcasts")
    return _cabinet_page(page, db, ctx, a)


def _vote(db: Session, ctx: ClubContext, athlete_id: str, poll_id: str, choices: list[Any]) -> str:
    """The answer from the cabinet; the athlete's id once checked. Commits."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    poll = db.get(Poll, poll_id)
    known = any(p.poll.id == poll_id for p in polls_of(db, ctx.club_id, athlete.id))
    if poll is None or not known:
        raise HTTPException(status_code=404)
    cast_vote(db, poll, athlete.id, choices, PollChannel.CABINET)
    db.commit()
    return athlete.id


@web.post("/my/polls/{poll_id}", dependencies=CABINET)
async def my_vote(
    poll_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    form = await request.form()
    try:
        athlete_id = _vote(db, ctx, a, poll_id, [str(c) for c in form.getlist("choices")])
    except ValidationFailed as exc:
        db.rollback()
        return _cabinet_page(page, db, ctx, a, {poll_id: exc.errors["choices"]})
    return redirect(f"/my/polls?a={athlete_id}", flash=("success", "polls.flash.answered"))


def cabinet_count(session: Session, ctx: ClubContext) -> int:
    """Polls that wait for an answer, of every athlete of the account (the menu)."""
    if not cabinets_on(session, ctx.club_id):
        return 0
    return sum(
        len(waiting_for(polls_of(session, ctx.club_id, m.athlete.id)))
        for m in PortalService(session, ctx).mine(ctx.today())
    )


def portal_brief(
    session: Session, ctx: ClubContext, athlete: Athlete, _card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    """The first page of the cabinet: the polls that wait for an answer."""
    return [
        PortalBrief(
            t.gettext("polls.portal.brief", question=p.poll.question), "accent", "/my/polls"
        )
        for p in waiting_for(polls_of(session, ctx.club_id, athlete.id))[:2]
    ]


# ---- API: the staff ---------------------------------------------------------------------------


def _poll_out(poll: Poll) -> PollOut:
    return PollOut(
        id=poll.id,
        broadcast_id=poll.broadcast_id,
        kind=poll.kind,
        subject=poll.subject,
        subject_on=poll.subject_on,
        question=poll.question,
        options=poll.options,
        multiple=poll.multiple,
        anonymous=poll.anonymous,
        is_open=is_open(poll),
        closes_at=aware(poll.closes_at),
    )


@api.get("/polls", response_model=PollOut)
def api_poll_of(broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> PollOut:
    """The poll of a broadcast that has gone out (the rights are the broadcast's)."""
    return _poll_out(PollService(db, ctx, perms).by_broadcast(broadcast_id))


@api.get("/polls/{poll_id}/results", response_model=ResultsOut)
def api_results(poll_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> ResultsOut:
    """The results by option and channel; of a named poll also who answered what and who
    has not answered."""
    svc = PollService(db, ctx, perms)
    poll, b = svc.get(poll_id)
    r = svc.results(poll, b)
    return ResultsOut(
        poll=_poll_out(poll),
        invited=r.invited,
        voted=r.voted,
        hidden=r.hidden,
        voted_cabinet=r.voted_cabinet,
        voted_telegram=r.voted_telegram,
        options=[OptionOut.model_validate(o, from_attributes=True) for o in r.options],
        answers=[
            AnswerOut(
                athlete_id=a.athlete_id,
                athlete=a.athlete,
                choices=list(a.choices),
                channel=a.channel,
                at=aware(a.at),
            )
            for a in r.answers
        ],
        waiting=[WaitingOut(athlete_id=i, athlete=name) for i, name in r.waiting],
        unseen=r.unseen,
        not_in_telegram=r.not_in_telegram,
    )


@api.get("/polls/{poll_id}/results.csv")
def api_csv(
    poll_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, _confirmed: Confirmed
) -> Response:
    """The same results as a file (UTF-8 with BOM, ``;``)."""
    return _csv(poll_id, page, db, ctx, perms)


@api.post("/polls/{poll_id}/close", response_model=PollOut)
def api_close(poll_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> PollOut:
    """Close the poll before its deadline; the right to send broadcasts is needed."""
    perms.require(CREATE)
    svc = PollService(db, ctx, perms)
    poll, _b = svc.get(poll_id)
    svc.close(poll)
    db.commit()
    return _poll_out(poll)


# ---- API: the cabinet -------------------------------------------------------------------------


def _my_out(p: MyPoll) -> MyPollOut:
    return MyPollOut(
        id=p.poll.id,
        question=p.poll.question,
        options=p.poll.options,
        multiple=p.poll.multiple,
        anonymous=p.poll.anonymous,
        is_open=p.open,
        closes_at=aware(p.poll.closes_at),
        answered=p.answered,
        can_answer=p.can_answer,
        choices=list(p.choices),
    )


@api.get("/my/athletes/{athlete_id}/polls", response_model=list[MyPollOut], dependencies=CABINET)
def api_my_polls(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[MyPollOut]:
    """Polls addressed to the account's athlete: open ones first."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    return [_my_out(p) for p in polls_of(db, ctx.club_id, athlete.id)]


@api.put(
    "/my/athletes/{athlete_id}/polls/{poll_id}/answer",
    response_model=MyPollOut,
    dependencies=CABINET,
)
def api_my_vote(
    athlete_id: str, poll_id: str, body: VoteIn, db: DbSession, ctx: ClubCtx
) -> MyPollOut:
    """Answer the poll for the athlete. One answer per athlete, whoever gives it and
    wherever: the last one counts; an anonymous vote cannot be changed."""
    checked = _vote(db, ctx, athlete_id, poll_id, list(body.choices))
    return next(_my_out(p) for p in polls_of(db, ctx.club_id, checked) if p.poll.id == poll_id)
