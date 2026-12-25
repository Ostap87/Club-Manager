"""The athlete list and its CSV export."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy import Select

from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.filters import QUICK, SWITCH, Field, FilterBar, Option
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import PREVIEW_ALL, ReportEngine, ReportState, to_csv
from app.core.ui import hidden_ui
from app.core.watch import count_export
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep
from app.modules.athletes import flags, queries
from app.modules.athletes.basket import Basket, may_select, selection_context
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.filters import AthleteFilters, athlete_filters, search_placeholder
from app.modules.athletes.models import Athlete, AthleteStatus, Attire
from app.modules.athletes.reports import EXPORT_COLUMNS, report_filters
from app.modules.athletes.service import (
    CONTACTS,
    CORE,
    DOCUMENTS,
    WEIGHT,
    AgeGroupService,
    AthleteService,
    MemberClubService,
)
from app.modules.athletes.views import AthleteView, _discipline_choices, _params

web = APIRouter(include_in_schema=False)

PAGE_SIZE = 24
VIEW_COOKIE = "scm_athletes_view"  # the last view, used when the address has none
MAX_FLAGS = 2
MAX_DISCIPLINES = 2


# ---- the filters ----------------------------------------------------------------------


def list_filter(
    request: Request, db: Any, ctx: ClubContext, perms: PermissionService, t: Any
) -> tuple[queries.AthleteFilter, AthleteFilters]:
    """The list filter of the address, without what the viewer may not use."""
    params = _params(request)
    f = queries.restrict(queries.AthleteFilter.from_params(params), hidden_ui(db, ctx.actor))
    f.by_page = True
    queries.drop_unreadable(f, weight=perms.can_read(WEIGHT), documents=perms.can_read(DOCUMENTS))
    extra = athlete_filters(db, ctx, perms, t, params)
    f.extra = extra.read(params)
    return f, extra


def _club_field(clubs: Sequence[Any], t: Any) -> Field:
    options = [Option(c.id, c.label, c.color) for c in clubs]
    options.append(Option(queries.NO_CLUB, t.gettext("athletes.clubs.none")))
    return Field(
        "club",
        t.gettext("athletes.chip.club.label"),
        "multi",
        tuple(options),
        place=SWITCH,
    )


def list_fields(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    t: Any,
    extra: AthleteFilters,
    *,
    clubs: Sequence[Any],
    disciplines: Sequence[Any],
    groups: Sequence[Any],
) -> list[Field]:
    """The club switch, what the list itself knows and the filters of the modules, each when
    the viewer may use it and there is something to choose."""
    hidden = hidden_ui(db, ctx.actor)
    _ = t.gettext
    fields = [_club_field(clubs, t)] if clubs and queries.UI_CLUB_TABS not in hidden else []
    if queries.UI_FILTERS in hidden:
        return fields

    def add(name: str, make: Callable[[], Field]) -> None:
        if queries.UI_FILTER_FIELDS[name] not in hidden:
            fields.append(make())

    if disciplines:
        add(
            "disciplines",
            lambda: Field(
                "discipline",
                _("athletes.field.disciplines"),
                "multi",
                tuple(Option(d.id, d.name, d.color) for d in disciplines),
                place=QUICK,
                chip="{value}",
                about="athletes.hints.discipline_family"
                if _has_families(db, ctx, disciplines)
                else "",
            ),
        )
    add(
        "statuses",
        lambda: Field(
            "status",
            _("athletes.field.status"),
            "multi",
            tuple(Option(s.value, _(f"athletes.status.{s.value}")) for s in AthleteStatus),
            place=QUICK,
        ),
    )
    add(
        "attire",
        lambda: Field(
            "attire",
            _("athletes.filter.attire"),
            "choice",
            tuple(Option(a.value, _(f"athletes.attire.{a.value}")) for a in Attire),
            place="training",
        ),
    )
    if groups:
        add(
            "age_groups",
            lambda: Field(
                "age",
                _("athletes.filter.age_group"),
                "multi",
                tuple(Option(g.key, g.name or _(g.label_key)) for g in groups),
                place="person",
                chip="{value}",
            ),
        )
    add(
        "minor",
        lambda: Field(
            "minor",
            _("athletes.filter.adulthood"),
            "choice",
            (
                Option("yes", _("athletes.filter.minors")),
                Option("no", _("athletes.filter.adults")),
            ),
            place="person",
            chip="{value}",
        ),
    )
    if perms.can_read(WEIGHT):
        add(
            "weight",
            lambda: Field(
                "weight",
                _("athletes.field.current_weight"),
                "range",
                place="training",
                ends=("wmin", "wmax"),
                unit=_("athletes.unit.kg"),
            ),
        )
    if perms.can_read(DOCUMENTS):
        add(
            "consent_missing",
            lambda: Field(
                "consent",
                _("athletes.filter.consent"),
                "multi",
                (Option("missing", _("athletes.filter.consent_missing")),),
                place="papers",
                chip="{value}",
            ),
        )
    return fields + extra.fields


# ---- the page -------------------------------------------------------------------------


def _flags(
    db: Any, ctx: ClubContext, perms: PermissionService, t: Any, views: Sequence[AthleteView]
) -> dict[str, list[tuple[str, str]]]:
    """(text, badge class) per athlete: the core flags, then those of the modules."""
    found = flags.athlete_flags(db, ctx, perms, [v.id for v in views], t) if views else {}
    tone = {"amber": "badge-warning", "red": "badge-danger", "rose": "badge-danger"}
    out: dict[str, list[tuple[str, str]]] = {}
    for v in views:
        items: list[tuple[str, str]] = []
        if v.consent_missing:
            items.append((t.gettext("athletes.flag.consent"), "badge-warning"))
        if v.emergency_missing:
            items.append((t.gettext("athletes.flag.emergency"), "badge-danger"))
        items += [(fl.label, tone.get(fl.color, "")) for fl in found.get(v.id, [])]
        out[v.id] = items
    return out


def _has_families(db: Any, ctx: ClubContext, disciplines: Sequence[Any]) -> bool:
    """Some active discipline has variants: the family rule needs its hint."""
    return any(len(expand_ids(db, ctx, [d.id])) > 1 for d in disciplines)


def _apply(
    stmt: Select[Any],
    f: queries.AthleteFilter,
    extra: AthleteFilters,
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    t: Any,
    groups: Sequence[Any],
) -> Select[Any]:
    today = ctx.today()
    ids = expand_ids(db, ctx, f.disciplines) if f.disciplines else None
    stmt = queries.apply_filter(
        stmt, f, today, groups, contacts=perms.can_read(CONTACTS), discipline_ids=ids
    )
    return extra.apply(stmt, f.extra)


def _list_context(
    request: Request, db: Any, ctx: ClubContext, perms: PermissionService, t: Any
) -> dict[str, Any]:
    hidden = hidden_ui(db, ctx.actor)
    f, extra = list_filter(request, db, ctx, perms, t)
    view = request.query_params.get("view") or request.cookies.get(VIEW_COOKIE) or "grid"
    view = view if view in ("grid", "table") else "grid"
    try:
        page_no = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page_no = 1
    member_clubs = MemberClubService(db, ctx)
    clubs = list(member_clubs.visible())
    no_clubs = not ctx.actor.is_admin and not member_clubs.coach_clubs(ctx.actor.user_id)
    svc_repo = AthleteService(db, ctx, perms, None)  # type: ignore[arg-type]
    if f.deleted and ctx.actor.is_admin:
        stmt = svc_repo.repo.query(include_deleted=True).where(Athlete.deleted_at.is_not(None))
    else:
        f.deleted = False
        stmt = svc_repo.repo.query()
    today = ctx.today()
    groups = AgeGroupService(db, ctx).groups()
    disciplines = _discipline_choices(db, ctx)
    left_count = 0  # how many the page leaves out, for the link that shows them
    if f.hides_left:
        gone = replace(f, statuses=[AthleteStatus.LEFT.value])
        left_count = svc_repo.repo.count(_apply(stmt, gone, extra, db, ctx, perms, t, groups))
    stmt = _apply(stmt, f, extra, db, ctx, perms, t, groups)
    total = svc_repo.repo.count(stmt)
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page_no = min(page_no, pages)
    rows = svc_repo.repo.list(stmt.limit(PAGE_SIZE).offset((page_no - 1) * PAGE_SIZE))
    athletes = [AthleteView(a, today, perms, groups) for a in rows]
    base = f.to_params()
    can_select = may_select(db, ctx, perms)
    selected = set(Basket(db, ctx, perms).ids()) if can_select else set()

    def address(params: list[tuple[str, str]]) -> str:
        return "/athletes?" + urlencode(params) if params else "/athletes"

    def with_view(params: list[tuple[str, str]], v: str | None = None) -> list[tuple[str, str]]:
        return [*params, ("view", v or view)]

    def club_url(club_id: str | None) -> str:
        return address(with_view(f.to_params(clubs=[club_id] if club_id else [])))

    def url(**kw: Any) -> str:
        params = with_view(
            f.to_params(**{k: v for k, v in kw.items() if k == "sort"}), kw.get("view")
        )
        page = kw.get("page", 1 if "sort" in kw or "view" in kw else page_no)
        if page > 1:
            params.append(("page", str(page)))
        return address(params)

    fields = list_fields(
        db, ctx, perms, t, extra, clubs=clubs, disciplines=disciplines, groups=groups
    )
    bar = FilterBar(
        "athletes",
        "/athletes",
        fields,
        _params(request),
        t,
        placeholder=t.gettext(search_placeholder(perms)),
        keep=[
            ("deleted", "1" if f.deleted else ""),
            ("left", "1" if f.left else ""),
            ("sort", f.sort if f.sort != "name" else ""),
            ("view", view),
        ],
    )
    show_switch = (
        bool(clubs)
        and queries.UI_CLUB_TABS not in hidden
        and (ctx.actor.is_admin or len(clubs) >= 2)
    )
    club_tab = f.clubs[0] if len(f.clubs) == 1 else ("" if not f.clubs else None)
    if not show_switch:
        club_tab = None
    return {
        "f": f,
        "bar": bar,
        # Also a value nothing answers to: a club that is not the viewer's, a discipline
        # that is switched off.
        "narrowed": bar.narrowed or bool(f.clubs or f.disciplines or f.age_groups),
        "view": view,
        "athletes": athletes,
        "flags": _flags(db, ctx, perms, t, athletes),
        "selected": selected,
        "can_select": can_select,
        **selection_context(db, ctx, perms, len(selected)),
        "total": total,
        "left_count": left_count,
        "left_url": address(with_view(f.to_params(left=not f.left))),
        "page_no": page_no,
        "pages": pages,
        "url": url,
        "query": urlencode(base),
        "clubs": clubs,
        "no_clubs": no_clubs,
        "show_club_switch": show_switch,
        "club_url": club_url,
        "club_tab": club_tab,
        "no_club": queries.NO_CLUB,
        "can_create": perms.decision(f"{CORE}.create") != Decision.DENY,
        "can_weight": perms.can_read(WEIGHT),
        "can_contacts": perms.can_read(CONTACTS),
        "can_documents": perms.can_read(DOCUMENTS),
        "max_flags": MAX_FLAGS,
        "max_disciplines": MAX_DISCIPLINES,
        "oob": False,
    }


# ---- web: list ------------------------------------------------------------------------


@web.get("/athletes")
def athletes_list(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{CORE}.read")
    context = _list_context(request, db, ctx, perms, page.t)
    if page.is_htmx and request.headers.get("HX-Target") == "results":
        context["oob"] = True
        return page.render("athletes/_results.html", **context)
    return page.render("athletes/list.html", **context)


@web.get("/athletes/export.csv")
def athletes_export(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    _confirmed: Confirmed,
) -> Response:
    """CSV of the current list filter; the full column choice lives in the report builder."""
    perms.require(f"{CORE}.export")
    engine = ReportEngine(db, ctx, perms, page.t)
    ds = engine.dataset("athletes")
    if ds is None:
        raise PermissionDenied(f"{CORE}.read")
    f, _extra = list_filter(request, db, ctx, perms, page.t)
    state = ReportState.from_dict({"filters": report_filters(f)}, ds)
    state.columns = [c.key for c in ds.columns if c.key in EXPORT_COLUMNS]
    result = engine.run(ds, state, PREVIEW_ALL)
    record(db, "export", "athlete", None, summary=f"athletes.csv rows={result.total}")
    count_export(db, len(result.rows))
    db.commit()
    stamp = ctx.today().strftime("%Y%m%d")
    return Response(
        to_csv(result.columns, result.rows, page.t),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="athletes-{stamp}.csv"'},
    )
