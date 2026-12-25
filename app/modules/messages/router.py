"""Messages: the staff's pages ("/messages"), the cabinet's page ("/my/messages") and the
API of both."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, Option
from app.core.i18n import Translator
from app.core.models import Role
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.extensions import PortalBrief
from app.modules.athletes.filters import people_bar
from app.modules.athletes.models import Athlete
from app.modules.messages.models import CabinetAnnouncement, CabinetMessage
from app.modules.messages.schemas import (
    AnnouncementIn,
    AnnouncementOut,
    AudienceOptionOut,
    AudienceOut,
    MessageIn,
    MessageOut,
    ThreadOut,
)
from app.modules.messages.service import (
    BODY_MAX,
    MESSAGE,
    TITLE_MAX,
    MessageService,
    cabinet_unread,
    cabinets_on,
    news_for,
)
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["messages"])


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    """The cabinet's side exists only while the cabinets do: with the portal module
    switched off nobody reads or writes from an athlete's account."""
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


# ---- the staff ------------------------------------------------------------------------


def _staff_page(
    page: Any,
    svc: MessageService,
    *,
    athlete: Athlete | None = None,
    errors: dict[str, str] | None = None,
    draft: str = "",
) -> Response:
    today = svc.ctx.today()
    t = page.t
    unread = (Option("yes", t.gettext("messages.filter.unread")),)
    # The filters stay while the threads are opened one after another.
    people = people_bar(
        svc.session,
        svc.ctx,
        svc.perms,
        t,
        page.request,
        "threads",
        f"/messages/{athlete.id}" if athlete is not None else "/messages",
        [Field("unread", t.gettext("messages.threads"), "choice", unread, QUICK)],
        filters_of_people=False,
    )
    who = people.ids
    pager = people.paginate(svc.found(who, unread=bool(people.bar.one("unread"))))
    context: dict[str, Any] = {
        "bar": people.bar,
        "pager": pager,
        "threads": svc.threads(pager.rows),
        "found": svc.without_thread(who) if who is not None else [],
        "can_write": svc.can_write(),
        "body_max": BODY_MAX,
        "errors": errors or {},
        "draft": draft,
        "current": athlete,
        "thread": [],
        "holders": [],
    }
    if athlete is not None:
        context["thread"] = svc.thread(athlete)
        # Who will really read it: live access of an account that can sign in, while the
        # cabinets are open.
        context["holders"] = [
            r
            for r in PortalService(svc.session, svc.ctx).links_of(athlete, today)
            if r.valid and r.user.is_active and cabinets_on(svc.session, svc.ctx.club_id)
        ]
    return page.render(  # type: ignore[no-any-return]
        "messages/staff.html", status_code=422 if errors else 200, **context
    )


@web.get("/messages")
def staff_threads(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{MESSAGE}.read")
    return _staff_page(page, MessageService(db, ctx))


def _news_page(
    page: Any,
    svc: MessageService,
    *,
    closed: bool = False,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "messages/news.html",
        status_code=422 if errors else 200,
        rows=svc.announcements(page.t, with_closed=closed),
        closed=closed,
        choices=svc.audience_choices() if svc.can_write() else [],
        can_write=svc.can_write(),
        body_max=BODY_MAX,
        title_max=TITLE_MAX,
        errors=errors or {},
        v=values or {},
    )


@web.get("/messages/announcements")
def staff_news(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, closed: str = ""
) -> Response:
    perms.require(f"{MESSAGE}.read")
    return _news_page(page, MessageService(db, ctx), closed=closed == "1")


@web.post("/messages/announcements")
async def staff_announce(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{MESSAGE}.update")
    svc = MessageService(db, ctx)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("title", "body", "target")}
    try:
        svc.announce(values["title"], values["body"], values["target"])
    except ValidationFailed as exc:
        db.rollback()
        return _news_page(page, svc, errors=exc.errors, values=values)
    db.commit()
    return redirect("/messages/announcements", flash=("success", "messages.flash.announced"))


@web.post("/messages/announcements/{news_id}/close")
def staff_news_close(news_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{MESSAGE}.update")
    MessageService(db, ctx).close(news_id)
    db.commit()
    return redirect("/messages/announcements", flash=("success", "messages.flash.closed"))


@web.post("/messages/announcements/{news_id}/delete")
def staff_news_delete(news_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    MessageService(db, ctx).remove_news(news_id)
    db.commit()
    return redirect("/messages/announcements", flash=("success", "messages.flash.deleted"))


@web.get("/messages/{athlete_id}")
def staff_thread(
    athlete_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{MESSAGE}.read")
    svc = MessageService(db, ctx)
    athlete = svc.staff_athlete(athlete_id)
    svc.mark_seen(athlete.id, "t")
    db.commit()
    return _staff_page(page, svc, athlete=athlete)


@web.post("/messages/{athlete_id}")
async def staff_send(
    athlete_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{MESSAGE}.update")
    svc = MessageService(db, ctx)
    athlete = svc.staff_athlete(athlete_id)
    body = str((await request.form()).get("body") or "")
    try:
        svc.send(athlete, body, from_staff=True)
    except ValidationFailed as exc:
        db.rollback()
        return _staff_page(page, svc, athlete=athlete, errors=exc.errors, draft=body)
    db.commit()
    # The search of the threads stays, as when they are opened one after another.
    query = request.url.query
    return redirect(f"/messages/{athlete.id}{'?' if query else ''}{query}")


@web.post("/messages/{athlete_id}/{message_id}/delete")
def staff_message_delete(
    athlete_id: str, message_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = MessageService(db, ctx)
    athlete = svc.staff_athlete(athlete_id)
    message = svc.messages.get(message_id)
    if message.athlete_id != athlete.id:
        return Response(status_code=404)
    svc.remove(message.id)
    db.commit()
    return redirect(f"/messages/{athlete.id}", flash=("success", "messages.flash.deleted"))


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The athlete profile of the staff: a way into the thread."""
    svc = MessageService(session, ctx)
    thread = svc.thread(athlete)
    return {"athlete": athlete, "count": len(thread), "last": thread[-1] if thread else None}


def staff_unread(session: Session, ctx: ClubContext) -> int:
    return MessageService(session, ctx).staff_unread()


# ---- the cabinet ----------------------------------------------------------------------


def _cabinet_page(
    page: Any,
    db: Session,
    ctx: ClubContext,
    a: str,
    *,
    errors: dict[str, str] | None = None,
    draft: str = "",
) -> Response:
    today = ctx.today()
    mine = PortalService(db, ctx).mine(today)
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    svc = MessageService(db, ctx)
    athlete = current.athlete
    thread = svc.thread(athlete)
    news = news_for(db, ctx.club_id, athlete, today)
    unread = {m.athlete.id: sum(cabinet_unread(svc, m.athlete, today)) for m in mine}
    if not errors:  # opening the page reads everything on it
        svc.mark_seen(athlete.id, "t", "n")
        db.commit()
    return page.render(  # type: ignore[no-any-return]
        "messages/my.html",
        status_code=422 if errors else 200,
        mine=mine,
        current=current,
        athlete=athlete,
        thread=thread,
        news=news,
        unread=unread,
        body_max=BODY_MAX,
        errors=errors or {},
        draft=draft,
    )


@web.get("/my/messages", dependencies=CABINET)
def cabinet_messages(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/messages")
    return _cabinet_page(page, db, ctx, a)


@web.post("/my/messages", dependencies=CABINET)
async def cabinet_send(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    body = str((await request.form()).get("body") or "")
    try:
        MessageService(db, ctx).send(athlete, body, from_staff=False)
    except ValidationFailed as exc:
        db.rollback()
        return _cabinet_page(page, db, ctx, athlete.id, errors=exc.errors, draft=body)
    db.commit()
    return redirect(f"/my/messages?a={athlete.id}")


def cabinet_count(session: Session, ctx: ClubContext) -> int:
    """Unread messages and announcements of every athlete of the account (the menu)."""
    if not cabinets_on(session, ctx.club_id):
        return 0
    today = ctx.today()
    svc = MessageService(session, ctx)
    return sum(
        sum(cabinet_unread(svc, m.athlete, today)) for m in PortalService(session, ctx).mine(today)
    )


def portal_brief(
    session: Session, ctx: ClubContext, athlete: Athlete, _card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    """The first page of the cabinet: what the account has not read yet."""
    unread = sum(cabinet_unread(MessageService(session, ctx), athlete, ctx.today()))
    if not unread:
        return []
    return [PortalBrief(t.ngettext("messages.portal.brief", unread), "accent", "/my/messages")]


# ---- API: the staff -------------------------------------------------------------------


def _message_out(m: CabinetMessage) -> MessageOut:
    return MessageOut.model_validate(m, from_attributes=True)


def _news_out(n: CabinetAnnouncement) -> AnnouncementOut:
    return AnnouncementOut.model_validate(n, from_attributes=True)


@api.get("/messages/threads", response_model=list[ThreadOut])
def api_threads(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[ThreadOut]:
    """Threads with the cabinets of the caller's athletes, the latest first."""
    perms.require(f"{MESSAGE}.read")
    return [
        ThreadOut(
            athlete_id=r.athlete.id,
            athlete_name=r.athlete.full_name,
            unread=r.unread,
            last=_message_out(r.last),
        )
        for r in MessageService(db, ctx).threads()
    ]


@api.get("/messages/threads/{athlete_id}", response_model=list[MessageOut])
def api_thread(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> list[MessageOut]:
    """The latest messages of the athlete's thread, oldest first. Reading marks the
    thread as read for the caller."""
    perms.require(f"{MESSAGE}.read")
    svc = MessageService(db, ctx)
    athlete = svc.staff_athlete(athlete_id)
    out = [_message_out(m) for m in svc.thread(athlete)]
    svc.mark_seen(athlete.id, "t")
    db.commit()
    return out


@api.post("/messages/threads/{athlete_id}", response_model=MessageOut, status_code=201)
def api_send(
    athlete_id: str, body: MessageIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> MessageOut:
    perms.require(f"{MESSAGE}.update")
    svc = MessageService(db, ctx)
    message = svc.send(svc.staff_athlete(athlete_id), body.body, from_staff=True)
    db.commit()
    return _message_out(message)


@api.delete("/messages/{message_id}", status_code=204)
def api_message_delete(
    message_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    """Take a message out of its thread (administrators). It is kept in the database
    and shown to nobody."""
    MessageService(db, ctx).remove(message_id)
    db.commit()
    return Response(status_code=204)


@api.get("/messages/audiences", response_model=list[AudienceOut])
def api_audiences(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[AudienceOut]:
    """Whom the caller may address an announcement to."""
    perms.require(f"{MESSAGE}.update")
    return [
        AudienceOut(
            kind=kind,
            options=[AudienceOptionOut(target=f"{kind}:{i}", name=name) for i, name in options]
            or [AudienceOptionOut(target=kind, name="")],
        )
        for kind, _label, options in MessageService(db, ctx).audience_choices()
    ]


@api.get("/messages/announcements", response_model=list[AnnouncementOut])
def api_news(
    request: Request, db: DbSession, ctx: ClubCtx, perms: Perms, closed: bool = False
) -> list[AnnouncementOut]:
    perms.require(f"{MESSAGE}.read")
    from app.core.i18n import get_translator

    rows = MessageService(db, ctx).announcements(get_translator("uk"), with_closed=closed)
    return [_news_out(r.news) for r in rows]


@api.post("/messages/announcements", response_model=AnnouncementOut, status_code=201)
def api_announce(
    body: AnnouncementIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> AnnouncementOut:
    perms.require(f"{MESSAGE}.update")
    news = MessageService(db, ctx).announce(body.title, body.body, body.target)
    db.commit()
    return _news_out(news)


@api.post("/messages/announcements/{news_id}/close", response_model=AnnouncementOut)
def api_news_close(news_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> AnnouncementOut:
    """Take the announcement down; the cabinets stop showing it."""
    perms.require(f"{MESSAGE}.update")
    news = MessageService(db, ctx).close(news_id)
    db.commit()
    return _news_out(news)


@api.delete("/messages/announcements/{news_id}", status_code=204)
def api_news_delete(news_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    MessageService(db, ctx).remove_news(news_id)
    db.commit()
    return Response(status_code=204)


# ---- API: the cabinet -----------------------------------------------------------------


@api.get(
    "/my/athletes/{athlete_id}/messages", response_model=list[MessageOut], dependencies=CABINET
)
def api_my_messages(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[MessageOut]:
    """The thread of the account's athlete with the club, oldest first. Reading marks
    it as read."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    svc = MessageService(db, ctx)
    out = [_message_out(m) for m in svc.thread(athlete)]
    svc.mark_seen(athlete.id, "t")
    db.commit()
    return out


@api.post(
    "/my/athletes/{athlete_id}/messages",
    response_model=MessageOut,
    status_code=201,
    dependencies=CABINET,
)
def api_my_send(athlete_id: str, body: MessageIn, db: DbSession, ctx: ClubCtx) -> MessageOut:
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    message = MessageService(db, ctx).send(athlete, body.body, from_staff=False)
    db.commit()
    return _message_out(message)


@api.get(
    "/my/athletes/{athlete_id}/announcements",
    response_model=list[AnnouncementOut],
    dependencies=CABINET,
)
def api_my_news(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[AnnouncementOut]:
    """Announcements addressed to the account's athlete that are still up."""
    today = ctx.today()
    athlete = PortalService(db, ctx).my_athlete(athlete_id, today).athlete
    out = [_news_out(n) for n in news_for(db, ctx.club_id, athlete, today)]
    MessageService(db, ctx).mark_seen(athlete.id, "n")
    db.commit()
    return out
