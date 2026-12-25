"""The personal cabinet ("/my") and the page where the staff gives access to it
("/athletes/{id}/account")."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.contact_ways import FIELD as WAYS_FIELD
from app.core.contact_ways import FORM_FIELD, MOBILE_NEEDED, ways_from_form
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.invitations.links import forget_link, invite_link, stash_link, stashed_link
from app.core.invitations.service import InvitationService
from app.core.models import Invitation, Role
from app.core.storage import StorageDep, file_response
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes import history
from app.modules.athletes.coach_contacts import out as contact_out
from app.modules.athletes.domain import age_on, format_phone
from app.modules.athletes.extensions import (
    PORTAL_DOCUMENTS,
    PORTAL_PAYMENT,
    PORTAL_PROFILE,
    PORTAL_RESULTS,
    PORTAL_SECTIONS,
    PORTAL_TRAINING,
)
from app.modules.athletes.models import MAX_PARENTS, Athlete
from app.modules.athletes.schemas import HistoryOut
from app.modules.athletes.selfedit import SELF_FIELDS
from app.modules.athletes.service import (
    RELATIONS,
    form_parents,
    messenger_left_out,
    parents_from_form,
)
from app.modules.portal import entry_code, minors, pages
from app.modules.portal.schemas import (
    AccountOut,
    BriefOut,
    CabinetCardOut,
    CabinetSummaryOut,
    CandidateOut,
    InvitationCreatedOut,
    InviteIn,
    LinkIn,
    LinkOut,
    MyAthleteOut,
    NextTrainingOut,
    OwnChangeOut,
    OwnDataIn,
    WaitingOut,
)
from app.modules.portal.service import (
    ACCOUNT,
    ADULT_AGE,
    SELF_AGE,
    Mine,
    PortalService,
    can_manage,
    invitation_relation,
    open_relations,
    own_taken,
)
from app.modules.portal.service import RELATIONS as LINK_RELATIONS

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["portal"])


def _link_path(athlete_id: str) -> str:
    """The only page the cookie with a fresh invitation link is sent to."""
    return f"/athletes/{athlete_id}/account"


def _is_athlete(ctx: ClubContext) -> bool:
    return ctx.actor.role == Role.ATHLETE


# ---- the cabinet ----------------------------------------------------------------------


def photo_url(athlete: Athlete, size: str = "") -> str | None:
    if not athlete.photo_key:
        return None
    version = (athlete.photo_thumb_key or athlete.photo_key).rsplit("/", 1)[-1].split(".")[0][-8:]
    return f"/my/photo/{athlete.id}?v={version}" + ("&size=thumb" if size else "")


def _current(page: Page, db: Session, ctx: ClubContext, a: str) -> tuple[list[Mine], Mine | None]:
    mine = pages.children(db, ctx)
    current = pages.choose(page, mine, a)
    if current is not None:
        entry_code.make(db, ctx, ctx.today())
    return mine, current


@web.get("/my")
def cabinet(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if not _is_athlete(ctx):  # the staff has the dashboard
        return redirect("/")
    mine, current = _current(page, db, ctx, a)
    if current is None:
        return page.render("portal/empty.html")
    today = ctx.today()
    return page.render(
        "portal/cabinet.html",
        mine=mine,
        athlete=current.athlete,
        first=pages.first_page(db, ctx, current.athlete, page.t),
        pressing=pages.pressing(db, ctx, mine, page.t) if len(mine) > 1 else (),
        icons=pages.ICONS,
        today=today,
        tomorrow=today + timedelta(days=1),
    )


def _section(page: Page, db: Session, ctx: ClubContext, a: str, section: str) -> Response:
    if not _is_athlete(ctx):
        return redirect("/")
    mine, current = _current(page, db, ctx, a)
    if current is None:
        return redirect(pages.HOME)
    return page.render(
        "portal/section.html",
        mine=mine,
        athlete=current.athlete,
        section=section,
        cards=pages.cards(db, ctx, current.athlete, section),
        icons=pages.ICONS,
        today=ctx.today(),
    )


@web.get("/my/training")
def cabinet_training(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    return _section(page, db, ctx, a, PORTAL_TRAINING)


@web.get("/my/payment")
def cabinet_payment(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    return _section(page, db, ctx, a, PORTAL_PAYMENT)


@web.get("/my/documents")
def cabinet_documents(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    return _section(page, db, ctx, a, PORTAL_DOCUMENTS)


@web.get("/my/results")
def cabinet_results(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    return _section(page, db, ctx, a, PORTAL_RESULTS)


def _history(
    db: Session, ctx: ClubContext, current: Mine, t: Translator, kind: str, n: str
) -> history.History:
    today = ctx.today()
    hidden = minors.parents_pay(db, current, today)
    return history.cabinet(db, ctx, current.athlete, t, kind, n, parents_pay=hidden)


@web.get("/my/history")
def cabinet_history(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    a: str = "",
    kind: str = "",
    n: str = "",
) -> Response:
    """What happened and when: the block alone for HTMX, or the page."""
    if not _is_athlete(ctx):
        return redirect("/")
    mine, current = _current(page, db, ctx, a)
    if current is None:
        return redirect(pages.HOME)
    events = _history(db, ctx, current, page.t, kind, n)
    response: Response = page.render(
        "athletes/_events.html" if page.is_htmx else "portal/history.html",
        mine=mine,
        athlete=current.athlete,
        events=events,
        base=f"/my/history?a={current.athlete.id}",
    )
    return history.unkept(request, response, events, "/my/history")


@web.get("/my/profile")
def cabinet_profile(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if not _is_athlete(ctx):
        return redirect("/")
    mine, current = _current(page, db, ctx, a)
    if current is None:
        return redirect(pages.HOME)
    athlete, today = current.athlete, ctx.today()
    return page.render(
        "portal/profile.html",
        mine=mine,
        current=current,
        athlete=athlete,
        age=age_on(athlete.birth_date, today),
        photo=photo_url(athlete),
        phone=format_phone(athlete.phone),
        emergency_phone=format_phone(athlete.emergency_phone),
        parents=[(p, format_phone(p.phone)) for p in athlete.parents],
        requests=PortalService(db, ctx).requests(athlete, page.t),
        cards=pages.cards(db, ctx, athlete, PORTAL_PROFILE),
    )


@web.get("/my/entry-code/scans")
def entry_code_scans(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    """What the open code asks: has it been read? (static/js/entry-code.js)"""
    if not _is_athlete(ctx):
        raise NotFound("entry code")
    scans = entry_code.scans(db, ctx, page.t)
    return JSONResponse({"scans": scans}, headers={"Cache-Control": "no-store"})


@web.get("/my/edit")
def cabinet_edit(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    svc = PortalService(db, ctx)
    current = svc.my_athlete(a, ctx.today())
    return page.render(
        "portal/edit.html",
        athlete=current.athlete,
        current=current,
        closed=minors.guarded(current, ctx.today()),
        v=_edit_form(svc.edit_values(current.athlete)),
        errors={},
        relations=RELATIONS,
        max_parents=MAX_PARENTS,
    )


def _edit_form(values: dict[str, Any]) -> dict[str, Any]:
    """The edit form's values: the parents' entries as flat `parent_<n>_<key>` fields."""
    return {**values, **form_parents(values)}


@web.post("/my/edit")
async def cabinet_edit_save(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    """Nothing changes yet: the edit goes to a coach or an administrator."""
    svc = PortalService(db, ctx)
    today = ctx.today()
    current = svc.my_athlete(a, today)
    form = await request.form()
    raw: dict[str, Any] = {f: str(form.get(f) or "") for f in SELF_FIELDS if f in form}
    if any(k.startswith("parent_") for k in form):
        raw["parents"] = parents_from_form(form.get)
    if form.get(f"{FORM_FIELD}1") is not None:
        raw[WAYS_FIELD] = ways_from_form(form.get)
    try:
        made = svc.propose(current.athlete, raw, today, minors.guarded(current, today))
    except ValidationFailed as exc:
        db.rollback()
        return page.render(
            "portal/edit.html",
            status_code=422,
            athlete=current.athlete,
            current=current,
            closed=minors.guarded(current, today),
            v=_edit_form(raw),
            errors=exc.errors,
            relations=RELATIONS,
            max_parents=MAX_PARENTS,
        )
    db.commit()
    if made.made:
        flash = ("success", "portal.flash.sent")
    elif made.withdrawn:
        flash = ("info", "portal.flash.dropped")
    elif made.kept:
        flash = ("info", "portal.flash.same")
    else:
        flash = ("info", "portal.flash.nothing")
    if messenger_left_out(raw):
        flash = ("warning", MOBILE_NEEDED)
    return redirect(f"{pages.PROFILE}?a={current.athlete.id}", flash=flash)


@web.post("/my/changes/{change_id}/withdraw")
def cabinet_withdraw(change_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    cr = PortalService(db, ctx).withdraw(change_id, ctx.today())
    db.commit()
    return redirect(f"{pages.PROFILE}?a={cr.entity_id}", flash=("success", "changes.withdrawn"))


@web.get("/my/photo/{athlete_id}")
def cabinet_photo(
    athlete_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep, size: str = ""
) -> Response:
    """The photo of an athlete linked to the signed-in account."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    return file_response(storage, athlete.photo_thumb_key if size == "thumb" else athlete.photo_key)


# ---- the staff: who has access to an athlete's cabinet --------------------------------


def _account_page(
    page: Any,
    request: Request,
    db: Session,
    ctx: ClubContext,
    perms: Any,
    settings: Any,
    athlete: Athlete,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    svc = PortalService(db, ctx)
    today = ctx.today()
    link = stashed_link(request, db, settings, ctx.actor)
    waiting = svc.waiting(athlete, settings)
    if link is not None and link["invitation"].id not in {i.id for i in waiting}:
        link = None  # a link of another athlete's invitation is not shown here
    relations = open_relations(db, athlete, today)
    links = svc.links_of(athlete, today)
    candidates = svc.candidates(athlete, today) if can_manage(perms) else []
    return page.render(  # type: ignore[no-any-return]
        "portal/account.html",
        status_code=422 if errors else 200,
        athlete=athlete,
        age=age_on(athlete.birth_date, today),
        links=links,
        # Two own accounts of one athlete (made before 1.4.1): the staff closes the extra.
        own_doubled=sum(1 for r in links if r.link.relation == "self") > 1,
        waiting=[(i, svc.invitation_state(i, settings), invitation_relation(i)) for i in waiting],
        relations=relations,
        candidates=candidates,
        # As whom an existing account can be linked (a parent's one: not as the athlete).
        link_relations=[r for r in LINK_RELATIONS if any(r in c.relations for c in candidates)],
        own_taken=own_taken(db, ctx.club_id, athlete.id),
        new_link=link,
        can_manage=can_manage(perms),
        invite_hours=settings.invite_hours,
        self_age=SELF_AGE,
        adult_age=ADULT_AGE,
        errors=errors or {},
        v=values
        or {"relation": relations[0] if relations else "", "display_name": "", "user_id": ""},
    )


@web.get("/athletes/{athlete_id}/account")
def account_page(
    athlete_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ACCOUNT}.read")
    athlete = PortalService(db, ctx).athlete(athlete_id)
    return _account_page(page, request, db, ctx, perms, settings, athlete)


@web.post("/athletes/{athlete_id}/account/invite")
async def account_invite(
    athlete_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ACCOUNT}.update")
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("relation", "display_name")}
    try:
        inv, token = svc.invite(
            athlete, values["relation"], values["display_name"], settings, ctx.today()
        )
    except ValidationFailed as exc:
        db.rollback()
        return _account_page(page, request, db, ctx, perms, settings, athlete, exc.errors, values)
    response = redirect(f"/athletes/{athlete.id}/account")
    stash_link(response, settings, inv, token, _link_path(athlete.id))
    return response


@web.post("/athletes/{athlete_id}/account/link")
async def account_link(
    athlete_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """The account exists already (a parent's second child): no invitation is needed."""
    perms.require(f"{ACCOUNT}.update")
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("relation", "user_id")}
    try:
        svc.link_account(athlete, values["user_id"], values["relation"], ctx.today())
    except ValidationFailed as exc:
        db.rollback()
        errors = {("link_" + k): v for k, v in exc.errors.items()}
        shown = {"relation": values["relation"], "display_name": "", "user_id": values["user_id"]}
        return _account_page(page, request, db, ctx, perms, settings, athlete, errors, shown)
    db.commit()
    return redirect(f"/athletes/{athlete.id}/account", flash=("success", "portal.flash.linked"))


def _waiting(
    db: Session, ctx: ClubContext, settings: Any, athlete_id: str, invitation_id: str
) -> tuple[Athlete, Invitation]:
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    return athlete, svc.invitation(athlete, invitation_id, settings)


@web.post("/athletes/{athlete_id}/account/invitations/{invitation_id}/renew")
def account_invitation_renew(
    athlete_id: str,
    invitation_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ACCOUNT}.update")
    athlete, inv = _waiting(db, ctx, settings, athlete_id, invitation_id)
    inv, token = InvitationService(db, settings).renew(ctx.actor, inv.id, authorized=True)
    response = redirect(f"/athletes/{athlete.id}/account")
    stash_link(response, settings, inv, token, _link_path(athlete.id))
    return response


@web.post("/athletes/{athlete_id}/account/invitations/{invitation_id}/revoke")
def account_invitation_revoke(
    athlete_id: str,
    invitation_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ACCOUNT}.update")
    athlete, inv = _waiting(db, ctx, settings, athlete_id, invitation_id)
    InvitationService(db, settings).revoke(ctx.actor, inv.id, authorized=True)
    response = redirect(f"/athletes/{athlete.id}/account", flash=("success", "invite.revoked"))
    forget_link(response, _link_path(athlete.id))
    return response


@web.post("/athletes/{athlete_id}/account/links/{link_id}/end")
def account_link_end(
    athlete_id: str, link_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ACCOUNT}.update")
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    svc.end_link(athlete, link_id)
    db.commit()
    return redirect(f"/athletes/{athlete.id}/account", flash=("success", "portal.flash.ended"))


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The athlete profile of the staff: how many accounts have the cabinet."""
    rows = PortalService(session, ctx).links_of(athlete, ctx.today())
    return {"count": sum(1 for r in rows if r.valid), "athlete": athlete}


# ---- API ------------------------------------------------------------------------------


def _mine_out(m: Mine, today: date) -> MyAthleteOut:
    a = m.athlete
    return MyAthleteOut(
        id=a.id,
        full_name=a.full_name,
        relation=m.link.relation,
        birth_date=a.birth_date,
        age=age_on(a.birth_date, today),
        member_club=a.live_club.name if a.live_club else None,
        disciplines=[d.name for d in a.disciplines],
        photo_url=photo_url(a),
    )


@api.get("/my/athletes", response_model=list[MyAthleteOut])
def api_my_athletes(db: DbSession, ctx: ClubCtx) -> list[MyAthleteOut]:
    """Athletes whose cabinet the signed-in account has: the athlete themselves, or the
    children of a parent. Empty for the staff."""
    today = ctx.today()
    return [_mine_out(m, today) for m in PortalService(db, ctx).mine(today)]


@api.get("/my/athletes/{athlete_id}/summary", response_model=CabinetSummaryOut)
def api_my_summary(athlete_id: str, db: DbSession, ctx: ClubCtx) -> CabinetSummaryOut:
    """The first page of the cabinet: the next training (before it, those that are off), what
    needs the person now, and which pages have something to show."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    first = pages.first_page(db, ctx, athlete, get_translator("uk"))
    return CabinetSummaryOut(
        trainings=[
            NextTrainingOut(
                **{k: v for k, v in asdict(x).items() if k not in ("contact", "contact_of")},
                contact=contact_out(x.contact),
            )
            for x in first.trainings
        ],
        lines=[BriefOut(**asdict(b)) for b in first.briefs],
        sections=first.sections,
    )


@api.get("/my/athletes/{athlete_id}/cards/{section}", response_model=list[CabinetCardOut])
def api_my_cards(
    athlete_id: str, section: str, db: DbSession, ctx: ClubCtx
) -> list[CabinetCardOut]:
    """The cards of one page of the cabinet: training, payment, documents or results."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    if section not in PORTAL_SECTIONS:
        raise NotFound(f"Section {section}")
    t = get_translator("uk")
    return [
        CabinetCardOut(
            key=c.card.key,
            title=t.gettext(c.card.label_key),
            data=c.card.out(c.data) if c.card.out else {},
        )
        for c in pages.cards(db, ctx, athlete, section)
    ]


@api.get("/my/athletes/{athlete_id}/history", response_model=HistoryOut)
def api_my_history(
    athlete_id: str, db: DbSession, ctx: ClubCtx, kind: str = "", n: int = history.PAGE
) -> HistoryOut:
    """What happened and when, newest first; `n` lines, by twenty; `kind` is one of `kinds`."""
    if not _is_athlete(ctx):  # the staff read it in the profile
        raise NotFound(f"Athlete {athlete_id}")
    current = PortalService(db, ctx).my_athlete(athlete_id, ctx.today())
    return HistoryOut.of(_history(db, ctx, current, get_translator("uk"), kind, str(n)))


def _payload_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, list | dict):  # the parents' entries
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _own_change_out(cr: Any) -> OwnChangeOut:
    return OwnChangeOut(
        id=cr.id,
        status=cr.status,
        fields={f: _payload_text(v) for f, v in cr.payload.items()},
        requested_at=cr.requested_at,
        decided_at=cr.decided_at,
        decision_note=cr.decision_note,
    )


@api.get("/my/athletes/{athlete_id}/changes", response_model=list[OwnChangeOut])
def api_my_changes(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[OwnChangeOut]:
    """The account's requests to change the athlete's data: those that wait and the
    latest decided ones."""
    svc = PortalService(db, ctx)
    athlete = svc.my_athlete(athlete_id, ctx.today()).athlete
    pending, done = svc.requests(athlete, get_translator("uk"))
    return [_own_change_out(r.cr) for r in [*pending, *done]]


@api.post("/my/athletes/{athlete_id}/changes", response_model=list[OwnChangeOut])
def api_my_change(
    athlete_id: str, body: OwnDataIn, db: DbSession, ctx: ClubCtx
) -> list[OwnChangeOut]:
    """Ask to change the own data. Nothing is changed until a coach or an administrator
    approves. A field given here is the wish for that field (the record's own value
    takes the wish back); a field left out keeps what was asked before. Returns the
    requests that wait now, one per group of fields (empty: nothing is asked). The own
    account of an athlete under 18 is refused (422) the parents and the emergency
    contact: those are for the parents or the coach to change."""
    svc = PortalService(db, ctx)
    today = ctx.today()
    mine = svc.my_athlete(athlete_id, today)
    outcome = svc.propose(
        mine.athlete, body.model_dump(exclude_unset=True), today, minors.guarded(mine, today)
    )
    db.commit()
    return [_own_change_out(cr) for cr in outcome.waiting]


@api.delete("/my/changes/{change_id}", status_code=204)
def api_my_change_withdraw(change_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    """Take a waiting request back."""
    PortalService(db, ctx).withdraw(change_id, ctx.today())
    db.commit()
    return Response(status_code=204)


def _waiting_out(svc: PortalService, settings: Any, inv: Invitation) -> WaitingOut:
    return WaitingOut(
        id=inv.id,
        display_name=inv.display_name,
        relation=invitation_relation(inv),
        state=svc.invitation_state(inv, settings),
        expires_at=inv.expires_at,
    )


@api.get("/athletes/{athlete_id}/account", response_model=AccountOut)
def api_account(
    athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> AccountOut:
    """Who has access to the athlete's cabinet and which invitations are waiting."""
    perms.require(f"{ACCOUNT}.read")
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    today = ctx.today()
    return AccountOut(
        relations=list(open_relations(db, athlete, today)),
        links=[
            LinkOut(
                id=r.link.id,
                user_id=r.user.id,
                display_name=r.user.display_name,
                relation=r.link.relation,
                valid=r.valid,
                since=r.link.created_at,
            )
            for r in svc.links_of(athlete, today)
        ],
        invitations=[_waiting_out(svc, settings, i) for i in svc.waiting(athlete, settings)],
        candidates=[
            CandidateOut(
                user_id=c.user.id,
                display_name=c.user.display_name,
                username=c.user.username,
                relations=list(c.relations),
            )
            for c in (svc.candidates(athlete, today) if can_manage(perms) else [])
        ],
    )


@api.post(
    "/athletes/{athlete_id}/account/invitations",
    response_model=InvitationCreatedOut,
    status_code=201,
)
def api_account_invite(
    athlete_id: str,
    body: InviteIn,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """Invite the athlete (from 15) or a parent (until 18) to the cabinet. The link is
    in the answer and is not shown again."""
    perms.require(f"{ACCOUNT}.update")
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    inv, token = svc.invite(athlete, body.relation, body.display_name or "", settings, ctx.today())
    url, local = invite_link(request, settings, token)
    out = InvitationCreatedOut(
        **_waiting_out(svc, settings, inv).model_dump(), url=url, local_only=local
    )
    return JSONResponse(
        out.model_dump(mode="json"), status_code=201, headers={"Cache-Control": "no-store"}
    )


@api.delete("/athletes/{athlete_id}/account/invitations/{invitation_id}", status_code=204)
def api_account_invitation_revoke(
    athlete_id: str,
    invitation_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ACCOUNT}.update")
    _athlete, inv = _waiting(db, ctx, settings, athlete_id, invitation_id)
    InvitationService(db, settings).revoke(ctx.actor, inv.id, authorized=True)
    return Response(status_code=204)


@api.post("/athletes/{athlete_id}/account/links", response_model=LinkOut, status_code=201)
def api_account_link(
    athlete_id: str, body: LinkIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> LinkOut:
    """Give an existing account (one of `candidates`) this athlete's cabinet too: a
    parent of several children uses one account."""
    perms.require(f"{ACCOUNT}.update")
    svc = PortalService(db, ctx)
    athlete = svc.athlete(athlete_id)
    link = svc.link_account(athlete, body.user_id, body.relation, ctx.today())
    db.commit()
    row = next(r for r in svc.links_of(athlete, ctx.today()) if r.link.id == link.id)
    return LinkOut(
        id=link.id,
        user_id=row.user.id,
        display_name=row.user.display_name,
        relation=link.relation,
        valid=row.valid,
        since=link.created_at,
    )


@api.delete("/athletes/{athlete_id}/account/links/{link_id}", status_code=204)
def api_account_link_end(
    athlete_id: str, link_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Take the access away (the link is ended, the account is not deleted)."""
    perms.require(f"{ACCOUNT}.update")
    svc = PortalService(db, ctx)
    svc.end_link(svc.athlete(athlete_id), link_id)
    db.commit()
    return Response(status_code=204)


__all__ = ["NotFound", "api", "profile_context", "web"]
