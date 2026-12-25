"""Notifications: inbox (/notifications), reminder rules, the user's settings
(/me/notifications), the admin tab (destinations, delivery log) and the JSON API.

Web requests never send anything: they only queue deliveries; the dispatch job sends.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Form, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.auth.deps import AdminActor, Auth, ClubCtx, DbSession, Perms, SettingsDep, client_ip
from app.core.context import Actor, ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, back_to, multi_params
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.notifications.cabinet import RULE_KINDS as CABINET_KINDS
from app.modules.notifications.cabinet import cabinets_ready
from app.modules.notifications.cabinet import reach_today as cabinet_reach
from app.modules.notifications.clubs import named as clubs_named
from app.modules.notifications.clubs import problems as club_problems
from app.modules.notifications.mail_settings import api as club_mail_api
from app.modules.notifications.mail_settings import web as club_mail_web
from app.modules.notifications.models import (
    Channel,
    Delivery,
    DestinationKind,
    NotificationDestination,
    NotificationPref,
    ReminderRule,
    RuleKind,
)
from app.modules.notifications.outgoing import config_for
from app.modules.notifications.rules import KINDS, hidden_kinds
from app.modules.notifications.schemas import (
    CountOut,
    DeliveryOut,
    DestinationIn,
    DestinationOut,
    LinkIn,
    LinkOut,
    NotificationOut,
    PrefIn,
    PrefOut,
    RuleIn,
    RuleOut,
    StatusOut,
    UpcomingItem,
    UpcomingOut,
)
from app.modules.notifications.service import (
    CHANNELS,
    NOTIFICATION,
    DeliveryLog,
    DestinationService,
    InboxService,
    MissedDebts,
    PrefService,
    RuleService,
)
from app.modules.notifications.settings import NotifySettings, get_notify_settings
from app.modules.notifications.widgets import upcoming

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/notifications", tags=["notifications"])
# Settings -> "Автоматичні листи" (first: its fixed paths come before "/{notification_id}/...").
web.include_router(club_mail_web)
api.include_router(club_mail_api)

# Contribution to the profiles module's "profile.tab" point (same attribute shape as
# its ProfileTab), so this module never imports the profiles module.
PROFILE_TAB = "profile.tab"


@dataclass(frozen=True)
class MeTab:
    key: str
    label_key: str
    href: str
    icon: str = "info"
    order: int = 100


ME_TAB = MeTab("notifications", "notifications.me.tab", "/me/notifications", "bell", 20)


def me_tabs(db: Session, actor: Actor, path: str) -> list[dict[str, Any]]:
    assert actor.club_id is not None
    access = ModuleAccess(db, actor.club_id)
    items = [t for m, t in registry.extensions(PROFILE_TAB) if access.is_enabled(m, actor.role)]
    return [
        {"label_key": t.label_key, "href": t.href, "icon": t.icon, "active": path == t.href}
        for t in sorted(items, key=lambda t: t.order)
    ]


def _bot_url(s: NotifySettings, code: str | None) -> str | None:
    if not s.telegram_bot_username or not code:
        return None
    return f"https://t.me/{s.telegram_bot_username.lstrip('@')}?start={code}"


def _form_values(form: FormData, lists: tuple[str, ...] = ()) -> dict[str, Any]:
    values: dict[str, Any] = {
        k: v for k, v in form.items() if isinstance(v, str) and k != "csrf_token"
    }
    for key in lists:
        values[key] = [str(x) for x in form.getlist(key)]
    return values


# ---- web: inbox ------------------------------------------------------------------------------


@web.get("/notifications")
def inbox_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = InboxService(db, ctx)
    unread_only = request.query_params.get("unread") == "1"
    return page.render(
        "notifications/inbox.html",
        items=svc.list(unread_only=unread_only),
        unread=svc.unread_count(),
        unread_only=unread_only,
        can_rules=perms.can_read(NOTIFICATION),
    )


@web.post("/notifications/read-all")
def inbox_read_all(db: DbSession, ctx: ClubCtx) -> Response:
    InboxService(db, ctx).mark_all_read()
    db.commit()
    return redirect("/notifications", flash=("success", "notifications.flash.all_read"))


@web.post("/notifications/{notification_id}/read")
def inbox_read(notification_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    n = InboxService(db, ctx).mark_read(notification_id)
    db.commit()
    target = n.link if n.link and n.link.startswith("/") and not n.link.startswith("//") else None
    return redirect(target or "/notifications")


# ---- web: rules ------------------------------------------------------------------------------


def _rules(db: Session, ctx: ClubContext, perms: PermissionService) -> RuleService:
    return RuleService(db, ctx, perms)


@web.get("/notifications/rules")
def rules_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = _rules(db, ctx, perms)
    rules = svc.list(include_deleted=ctx.actor.is_admin)
    # Every rule names its member club, also one that is switched off or in the trash:
    # such a rule is silent and must not look like a rule for all clubs. The same note
    # marks a group or address of such a club among the recipients of any rule.
    club_ids = [r.member_club_id for r in rules]
    dests = {d.id: d for d in svc.destinations()}
    return page.render(
        "notifications/rules.html",
        rules=rules,
        silent=svc.silent(rules),
        clubs={c.id: c for c in clubs_named(db, ctx.club_id, club_ids)},
        club_notes=club_problems(db, [*club_ids, *(d.member_club_id for d in dests.values())]),
        dests=dests,
        users={u.id: u for u in svc.users()},
        can_write=svc.can_write,
    )


def _rule_form(
    page: Page,
    svc: RuleService,
    *,
    rule: ReminderRule | None = None,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
    missed: MissedDebts | None = None,
) -> Response:
    if values is None:
        values = (
            {
                "name": rule.name,
                "kind": rule.kind,
                "days_before": rule.days_before,
                "send_time": rule.send_time,
                "enabled": rule.enabled,
                "member_club_id": rule.member_club_id or "",
                "discipline_id": rule.discipline_id or "",
                "custom_text": rule.custom_text or "",
                "custom_date": rule.custom_date.isoformat() if rule.custom_date else "",
                "destination_ids": rule.destination_ids or [],
                "user_ids": rule.user_ids or [],
                "emails": "\n".join(rule.emails or []),
                "to_cabinets": rule.to_cabinets,
            }
            if rule is not None
            else {
                "kind": RuleKind.BIRTHDAY.value,
                "days_before": 0,
                "send_time": "09:00",
                "enabled": True,
                "destination_ids": [],
                "user_ids": [],
            }
        )
    # The form offers the active member clubs; the club the rule already has stays among
    # them when it is switched off or in the trash, with a note, so that saving the form
    # does not quietly make it a rule for all clubs.
    choices = list(svc.clubs())
    stored = rule.member_club_id if rule is not None else None
    if stored and stored not in {c.id for c in choices}:
        choices += clubs_named(svc.session, svc.ctx.club_id, [stored])
    destinations = svc.destinations()
    off, allowed = hidden_kinds(svc.session, svc.ctx.club_id), svc.allowed_kinds()
    return page.render(
        "notifications/rule_form.html",
        status_code=status,
        rule=rule,
        v=values,
        errors=errors or {},
        missed=missed,
        # A kind whose module is off reports nothing: offered only to the rule that has it.
        # So is a kind the person may not choose: saving must not turn it into another one.
        kinds=[k for k in KINDS if (k in allowed and k not in off) or (rule and rule.kind == k)],
        clubs=choices,
        club_notes=club_problems(svc.session, [stored, *(d.member_club_id for d in destinations)]),
        disciplines=svc.disciplines(),
        destinations=destinations,
        users=svc.users(),
        is_admin=svc.is_admin,
        cabinet_kinds=CABINET_KINDS,
        cabinets=cabinets_ready(svc.session, svc.ctx.club_id),
        reach=cabinet_reach(svc.session, rule, svc.ctx.today())
        if rule is not None and rule.kind in allowed
        else None,
    )


def _rule_values(form: FormData, *, cabinets: bool) -> dict[str, Any]:
    values = _form_values(form, ("destination_ids", "user_ids"))
    values["enabled"] = form.get("enabled") == "true"
    if cabinets:
        # The switch is on the form only while the cabinets are on; without it the
        # stored value stays (an unticked box and a missing one post the same).
        values["to_cabinets"] = form.get("to_cabinets") == "true"
    return values


def _missed(exc: ValidationFailed) -> MissedDebts | None:
    return exc if isinstance(exc, MissedDebts) else None


@web.get("/notifications/rules/new")
def rule_new(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{NOTIFICATION}.create")
    return _rule_form(page, _rules(db, ctx, perms))


@web.post("/notifications/rules/new")
async def rule_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _rules(db, ctx, perms)
    values = _rule_values(await request.form(), cabinets=cabinets_ready(db, ctx.club_id))
    try:
        svc.create(values)
    except ValidationFailed as exc:
        db.rollback()
        return _rule_form(
            page, svc, values=values, errors=exc.errors, status=422, missed=_missed(exc)
        )
    db.commit()
    return redirect("/notifications/rules", flash=("success", "notifications.flash.rule_saved"))


@web.get("/notifications/rules/{rule_id}")
def rule_edit(rule_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = _rules(db, ctx, perms)
    return _rule_form(page, svc, rule=svc.get(rule_id))


@web.post("/notifications/rules/{rule_id}")
async def rule_update(
    rule_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _rules(db, ctx, perms)
    rule = svc.get(rule_id)
    values = _rule_values(await request.form(), cabinets=cabinets_ready(db, ctx.club_id))
    try:
        svc.update(rule, values)
    except ValidationFailed as exc:
        db.rollback()
        return _rule_form(
            page,
            svc,
            rule=svc.get(rule_id),
            values=values,
            errors=exc.errors,
            status=422,
            missed=_missed(exc),
        )
    db.commit()
    return redirect("/notifications/rules", flash=("success", "notifications.flash.rule_saved"))


@web.post("/notifications/rules/{rule_id}/delete")
def rule_delete(
    rule_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, _admin: AdminActor
) -> Response:
    svc = _rules(db, ctx, perms)
    svc.delete(svc.get(rule_id))
    db.commit()
    return redirect("/notifications/rules", flash=("success", "common.deleted"))


@web.post("/notifications/rules/{rule_id}/restore")
def rule_restore(
    rule_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, _admin: AdminActor
) -> Response:
    svc = _rules(db, ctx, perms)
    svc.restore(svc.get(rule_id, include_deleted=True))
    db.commit()
    return redirect("/notifications/rules", flash=("success", "common.restored"))


# ---- web: my notification settings --------------------------------------------------------


def _prefs_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    pref: NotificationPref,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    s = get_notify_settings()
    off = hidden_kinds(db, ctx.club_id)
    v = values or {
        "kinds": list(pref.kinds or KINDS),
        "channels": list(pref.channels or [Channel.IN_APP.value]),
        "email": pref.email or "",
    }
    return page.render(
        "notifications/prefs.html",
        status_code=status,
        pref=pref,
        v=v,
        errors=errors or {},
        kinds=[k for k in KINDS if k not in off],
        channels=CHANNELS,
        tabs=me_tabs(db, ctx.actor, page.request.url.path),
        bot_url=_bot_url(s, pref.link_code),
        bot_username=s.telegram_bot_username,
        telegram_configured=s.telegram_configured,
    )


@web.get("/me/notifications")
def prefs_page(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    return _prefs_page(page, db, ctx, PrefService(db, ctx).get())


@web.post("/me/notifications")
async def prefs_save(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = PrefService(db, ctx)
    values = _form_values(await request.form(), ("kinds", "channels"))
    if values["kinds"]:  # none ticked means all
        # What the page did not offer (its module is off) stays as it was.
        stored = svc.get().kinds or KINDS
        values["kinds"] += [k for k in hidden_kinds(db, ctx.club_id) if k in stored]
    try:
        svc.save(values)
    except ValidationFailed as exc:
        db.rollback()
        return _prefs_page(page, db, ctx, svc.get(), values=values, errors=exc.errors, status=422)
    db.commit()
    return redirect("/me/notifications", flash=("success", "notifications.flash.prefs_saved"))


@web.post("/me/notifications/telegram")
def prefs_link(
    page: PageDep,
    request: Request,
    settings: SettingsDep,
    auth: Auth,
    db: DbSession,
    ctx: ClubCtx,
    current_password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    svc = PrefService(db, ctx)
    try:
        svc.start_link(
            current_password, settings=settings, ip=client_ip(request), session=auth.session
        )
    except ValidationFailed as exc:
        db.rollback()
        return _prefs_page(page, db, ctx, svc.get(), errors=exc.errors, status=422)
    db.commit()
    return redirect("/me/notifications#telegram")


@web.post("/me/notifications/telegram/unlink")
def prefs_unlink(db: DbSession, ctx: ClubCtx) -> Response:
    PrefService(db, ctx).unlink()
    db.commit()
    return redirect("/me/notifications", flash=("success", "notifications.flash.unlinked"))


# ---- web: admin tab ----------------------------------------------------------------------------


def _log(page: Page, log_: DeliveryLog) -> dict[str, Any]:
    """The delivery log of the page: what the filters leave, a page of it."""
    t = page.t
    params = multi_params(page.request.query_params.multi_items())
    asked = (params.get("status") or [""])[0]
    status = asked if asked in DeliveryLog.STATUSES else ""

    def kind_label(kind: str) -> str:
        own = f"notifications.my.kind.{kind[3:]}"
        if not kind.startswith("my.") or not t.has(own):
            return t.gettext(f"notifications.kind.{kind}")
        return t.gettext("notifications.filter.to_cabinets", kind=t.gettext(own))

    kinds = sorted((kind_label(k), k) for k in log_.used(Delivery.kind))
    channels = [
        Option(c, t.gettext(f"notifications.channel.{c}")) for c in log_.used(Delivery.channel)
    ]
    fields = [
        Field(
            "kind",
            t.gettext("notifications.field.kind"),
            "choice",
            tuple(Option(k, label) for label, k in kinds),
            QUICK,
        ),
        Field(
            "channel", t.gettext("notifications.field.channel"), "choice", tuple(channels), QUICK
        ),
    ]
    # The state is the tab.
    bar = FilterBar(
        "deliveries",
        "/admin/notifications",
        [f for f in fields if len(f.options) > 1 or params.get(f.key)],
        params,
        t,
        t.gettext("notifications.filter.recipient"),
        keep=[("status", status)],
    )
    found = log_.found(bar)
    counts = log_.counts(found)
    total = counts.get(status, 0) if status else sum(counts.values())
    pager = bar.paginate(range(total))
    rows = log_.page(found, status, pager.rows)
    return {
        "bar": bar,
        "pager": pager,
        "deliveries": rows,
        "recipients": log_.names(rows),
        "counts": counts,
        "status_filter": status,
    }


def _admin_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    settings: Any,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    edit: NotificationDestination | None = None,
    status: int = 200,
) -> Response:
    from app.modules.athletes.service import MemberClubService

    dests = DestinationService(db, ctx)
    s = get_notify_settings()
    v = values
    if v is None:
        v = (
            {
                "name": edit.name,
                "kind": edit.kind,
                "address": edit.address,
                "member_club_id": edit.member_club_id or "",
                "is_active": edit.is_active,
            }
            if edit
            else {"kind": DestinationKind.TELEGRAM.value, "is_active": True}
        )
    destinations = dests.list()
    live = list(MemberClubService(db, ctx).list())
    # Names for the list: also a member club in the trash (its destination is silent).
    in_use = clubs_named(db, ctx.club_id, [d.member_club_id for d in destinations])
    labels = {c.id: c for c in [*live, *in_use]}
    # The form offers the live clubs, plus the one the edited destination already has.
    choices = list(live)
    stored = edit.member_club_id if edit is not None else None
    if stored and stored in labels and stored not in {c.id for c in live}:
        choices.append(labels[stored])
    return page.render(
        "notifications/admin.html",
        status_code=status,
        tab="notifications",
        destinations=destinations,
        **_log(page, DeliveryLog(db, ctx)),
        statuses=DeliveryLog.STATUSES,
        clubs=labels,
        club_choices=choices,
        club_notes=club_problems(db, labels),
        v=v,
        errors=errors or {},
        edit=edit,
        telegram_configured=s.telegram_configured,
        smtp_configured=config_for(db, ctx.club_id, s, settings) is not None,
        dry_run=s.is_dry_run(settings.env),
        public_url=bool(s.public_url),
    )


@web.get("/admin/notifications")
def admin_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    _admin: AdminActor,
) -> Response:
    q = request.query_params
    edit = DestinationService(db, ctx).get(q["edit"]) if q.get("edit") else None
    return _admin_page(page, db, ctx, settings, edit=edit)


@web.post("/admin/notifications/destinations")
async def admin_dest_create(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    _admin: AdminActor,
) -> Response:
    values = _form_values(await request.form())
    values["is_active"] = values.get("is_active") == "true"
    try:
        DestinationService(db, ctx).create(values)
    except ValidationFailed as exc:
        db.rollback()
        return _admin_page(page, db, ctx, settings, values=values, errors=exc.errors, status=422)
    db.commit()
    return redirect("/admin/notifications", flash=("success", "notifications.flash.dest_saved"))


@web.post("/admin/notifications/destinations/{dest_id}")
async def admin_dest_update(
    dest_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    _admin: AdminActor,
) -> Response:
    svc = DestinationService(db, ctx)
    d = svc.get(dest_id)
    values = _form_values(await request.form())
    values["is_active"] = values.get("is_active") == "true"
    try:
        svc.update(d, values)
    except ValidationFailed as exc:
        db.rollback()
        return _admin_page(
            page,
            db,
            ctx,
            settings,
            values=values,
            errors=exc.errors,
            edit=svc.get(dest_id),
            status=422,
        )
    db.commit()
    return redirect("/admin/notifications", flash=("success", "notifications.flash.dest_saved"))


@web.post("/admin/notifications/destinations/{dest_id}/delete")
def admin_dest_delete(dest_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = DestinationService(db, ctx)
    svc.delete(svc.get(dest_id))
    db.commit()
    return redirect("/admin/notifications", flash=("success", "common.deleted"))


@web.post("/admin/notifications/destinations/{dest_id}/restore")
def admin_dest_restore(dest_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = DestinationService(db, ctx)
    svc.restore(svc.get(dest_id, include_deleted=True))
    db.commit()
    return redirect("/admin/notifications", flash=("success", "common.restored"))


@web.post("/admin/notifications/destinations/{dest_id}/test")
def admin_dest_test(dest_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = DestinationService(db, ctx)
    svc.queue_test(svc.get(dest_id))
    db.commit()
    return redirect("/admin/notifications", flash=("info", "notifications.flash.test_queued"))


@web.post("/admin/notifications/deliveries/{delivery_id}/retry")
def admin_retry(
    delivery_id: str, request: Request, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    DeliveryLog(db, ctx).retry(delivery_id)
    db.commit()
    back = back_to(request, "/admin/notifications")
    return redirect(back, flash=("info", "notifications.flash.retry_queued"))


# ---- API ---------------------------------------------------------------------------------------


def _pref_out(p: NotificationPref) -> PrefOut:
    return PrefOut(
        kinds=list(p.kinds or KINDS),
        channels=list(p.channels or [Channel.IN_APP.value]),
        email=p.email,
        telegram_linked=bool(p.telegram_chat_id),
        telegram_linked_at=p.telegram_linked_at,
    )


def _rule_out(r: ReminderRule) -> RuleOut:
    out = RuleOut.model_validate(r)
    out.deleted = r.deleted_at is not None
    return out


def _dest_out(d: NotificationDestination) -> DestinationOut:
    out = DestinationOut.model_validate(d)
    out.deleted = d.deleted_at is not None
    return out


@api.get("", response_model=list[NotificationOut])
def api_inbox(db: DbSession, ctx: ClubCtx, unread: bool = False) -> list[NotificationOut]:
    return [
        NotificationOut.model_validate(n) for n in InboxService(db, ctx).list(unread_only=unread)
    ]


@api.get("/unread-count", response_model=CountOut)
def api_unread(db: DbSession, ctx: ClubCtx) -> CountOut:
    return CountOut(count=InboxService(db, ctx).unread_count())


@api.post("/read-all", response_model=CountOut)
def api_read_all(db: DbSession, ctx: ClubCtx) -> CountOut:
    n = InboxService(db, ctx).mark_all_read()
    db.commit()
    return CountOut(count=n)


@api.get("/upcoming", response_model=UpcomingOut)
def api_upcoming(db: DbSession, ctx: ClubCtx) -> UpcomingOut:
    data = upcoming(db, ctx)
    return UpcomingOut(
        events=[
            UpcomingItem(
                kind=e["kind"], on=e["on"], days=e["days"], title=e["title"], href=e["href"]
            )
            for e in data["events"]
        ],
        failed=data["failed"],
        unread=data["unread"],
    )


@api.get("/preferences", response_model=PrefOut)
def api_prefs(db: DbSession, ctx: ClubCtx) -> PrefOut:
    return _pref_out(PrefService(db, ctx).get())


@api.put("/preferences", response_model=PrefOut)
def api_prefs_save(body: PrefIn, db: DbSession, ctx: ClubCtx) -> PrefOut:
    p = PrefService(db, ctx).save(body.model_dump(exclude_unset=True))
    db.commit()
    return _pref_out(p)


def link_refused(exc: ValidationFailed) -> JSONResponse:
    """The answer of PUT /api/v1/auth/email to a wrong password, for the same check."""
    return JSONResponse({"detail": "invalid", "errors": exc.errors}, status_code=400)


@api.post("/telegram/link", response_model=LinkOut, responses={400: {}})
def api_link(
    body: LinkIn,
    db: DbSession,
    ctx: ClubCtx,
    request: Request,
    settings: SettingsDep,
    auth: Auth,
) -> LinkOut | JSONResponse:
    try:
        p = PrefService(db, ctx).start_link(
            body.current_password, settings=settings, ip=client_ip(request), session=auth.session
        )
    except ValidationFailed as exc:
        db.rollback()
        return link_refused(exc)
    db.commit()
    assert p.link_code and p.link_code_expires_at
    return LinkOut(
        code=p.link_code,
        expires_at=p.link_code_expires_at,
        command=f"/start {p.link_code}",
        bot_url=_bot_url(get_notify_settings(), p.link_code),
    )


@api.delete("/telegram/link", response_model=PrefOut)
def api_unlink(db: DbSession, ctx: ClubCtx) -> PrefOut:
    p = PrefService(db, ctx).unlink()
    db.commit()
    return _pref_out(p)


@api.get("/rules", response_model=list[RuleOut])
def api_rules(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[RuleOut]:
    return [_rule_out(r) for r in _rules(db, ctx, perms).list()]


@api.post("/rules", response_model=RuleOut, status_code=201)
def api_rule_create(body: RuleIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> RuleOut:
    r = _rules(db, ctx, perms).create(body.model_dump(exclude_unset=True))
    db.commit()
    return _rule_out(r)


@api.get("/rules/{rule_id}", response_model=RuleOut)
def api_rule(rule_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> RuleOut:
    return _rule_out(_rules(db, ctx, perms).get(rule_id))


@api.patch("/rules/{rule_id}", response_model=RuleOut)
def api_rule_update(
    rule_id: str, body: RuleIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> RuleOut:
    svc = _rules(db, ctx, perms)
    r = svc.update(svc.get(rule_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _rule_out(r)


@api.delete("/rules/{rule_id}", status_code=204)
def api_rule_delete(rule_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = _rules(db, ctx, perms)
    svc.delete(svc.get(rule_id))
    db.commit()
    return Response(status_code=204)


@api.post("/rules/{rule_id}/restore", response_model=RuleOut)
def api_rule_restore(rule_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> RuleOut:
    svc = _rules(db, ctx, perms)
    r = svc.get(rule_id, include_deleted=True)
    svc.restore(r)
    db.commit()
    return _rule_out(r)


@api.get("/destinations", response_model=list[DestinationOut])
def api_dests(db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> list[DestinationOut]:
    return [_dest_out(d) for d in DestinationService(db, ctx).list()]


@api.post("/destinations", response_model=DestinationOut, status_code=201)
def api_dest_create(
    body: DestinationIn, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> DestinationOut:
    d = DestinationService(db, ctx).create(body.model_dump(exclude_unset=True))
    db.commit()
    return _dest_out(d)


@api.patch("/destinations/{dest_id}", response_model=DestinationOut)
def api_dest_update(
    dest_id: str, body: DestinationIn, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> DestinationOut:
    svc = DestinationService(db, ctx)
    d = svc.update(svc.get(dest_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _dest_out(d)


@api.delete("/destinations/{dest_id}", status_code=204)
def api_dest_delete(dest_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = DestinationService(db, ctx)
    svc.delete(svc.get(dest_id))
    db.commit()
    return Response(status_code=204)


@api.post("/destinations/{dest_id}/restore", response_model=DestinationOut)
def api_dest_restore(
    dest_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> DestinationOut:
    svc = DestinationService(db, ctx)
    d = svc.get(dest_id, include_deleted=True)
    svc.restore(d)
    db.commit()
    return _dest_out(d)


@api.post("/destinations/{dest_id}/test", status_code=202)
def api_dest_test(dest_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> JSONResponse:
    svc = DestinationService(db, ctx)
    d = svc.queue_test(svc.get(dest_id))
    db.commit()
    return JSONResponse({"delivery_id": d.id if d else None, "status": "queued"}, status_code=202)


@api.get("/deliveries", response_model=list[DeliveryOut])
def api_deliveries(
    db: DbSession, ctx: ClubCtx, _admin: AdminActor, status: str = ""
) -> list[DeliveryOut]:
    return [DeliveryOut.model_validate(d) for d in DeliveryLog(db, ctx).list(status)]


@api.post("/deliveries/{delivery_id}/retry", response_model=DeliveryOut)
def api_retry(delivery_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> DeliveryOut:
    d = DeliveryLog(db, ctx).retry(delivery_id)
    db.commit()
    return DeliveryOut.model_validate(d)


@api.get("/status", response_model=StatusOut)
def api_status(db: DbSession, ctx: ClubCtx, settings: SettingsDep, _admin: AdminActor) -> StatusOut:
    s = get_notify_settings()
    return StatusOut(
        telegram_configured=s.telegram_configured,
        smtp_configured=config_for(db, ctx.club_id, s, settings) is not None,
        dry_run=s.is_dry_run(settings.env),
        public_url_set=bool(s.public_url),
        deliveries=DeliveryLog(db, ctx).counts(),
    )


@api.post("/{notification_id}/read", response_model=NotificationOut)
def api_read(notification_id: str, db: DbSession, ctx: ClubCtx) -> NotificationOut:
    n = InboxService(db, ctx).mark_read(notification_id)
    db.commit()
    return NotificationOut.model_validate(n)
