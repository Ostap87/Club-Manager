"""The athlete list and its CSV export."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import Select

from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.core.numbers import fmt_number
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import (
    EXTENSION_POINT,
    PREVIEW_ALL,
    DatasetExtension,
    ReportEngine,
    ReportFilter,
    ReportState,
    RunContext,
    to_csv,
)
from app.core.ui import hidden_ui, module_hidden
from app.core.watch import count_export
from app.core.web.templating import PageDep
from app.modules.athletes import flags, queries
from app.modules.athletes.basket import Basket, may_select, selection_context
from app.modules.athletes.disciplines import expand_ids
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
PANEL_COOKIE = "scm_athletes_filters"  # "1": the panel stays open (from 1024 px)
LIST_KINDS = ("choice", "multi", "bool", "range")  # module filter kinds the list offers
MAX_FLAGS = 2
MAX_DISCIPLINES = 2


# ---- filters of other modules (``ReportFilter.list_filter``) -------------------------


@dataclass(frozen=True)
class ListFilter:
    """A module's report filter offered in the list, with its options resolved."""

    spec: ReportFilter
    options: list[tuple[str, str]]

    @property
    def key(self) -> str:
        return self.spec.key

    @property
    def param(self) -> str:
        return f"f.{self.spec.key}"

    @property
    def kind(self) -> str:
        return self.spec.kind


def module_filters(db: Any, ctx: ClubContext, perms: PermissionService, t: Any) -> list[ListFilter]:
    """List filters of the modules that are on for the viewer, not hidden from them, and
    whose resource the viewer may read."""
    if queries.UI_FILTERS in hidden_ui(db, ctx.actor):
        return []
    access = ModuleAccess(db, ctx.club_id)
    out: list[ListFilter] = []
    for module, ext in registry.extensions(EXTENSION_POINT):
        if (
            not isinstance(ext, DatasetExtension)
            or ext.dataset != "athletes"
            or not access.is_enabled(module, ctx.actor.role)
            or module_hidden(db, ctx.actor, module)
        ):
            continue
        for spec in ext.filters:
            if spec.list_filter and spec.kind in LIST_KINDS and perms.can_read(spec.resource):
                options = spec.options(db, ctx, t) if spec.options else []
                out.append(ListFilter(spec, options))
    return sorted(out, key=lambda lf: lf.spec.order)


def _float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ".")) if raw else None
    except ValueError:
        return None


def parse_extra(
    params: Mapping[str, Sequence[str]], filters: Sequence[ListFilter]
) -> dict[str, Any]:
    """Values of the module filters, in the report builder's format. A value the filter
    does not offer is dropped, so it neither filters nor shows a chip."""

    def one(k: str) -> str:
        v = params.get(k) or [""]
        return str(v[0]).strip()

    out: dict[str, Any] = {}
    for lf in filters:
        known = {v for v, _ in lf.options}
        if lf.kind == "multi":
            vals = [str(v) for v in params.get(lf.param, []) if v and (not known or v in known)]
            if vals:
                out[lf.key] = list(dict.fromkeys(vals))[:50]
        elif lf.kind == "range":
            lo, hi = _float(one(lf.param + ".min")), _float(one(lf.param + ".max"))
            if lo is not None or hi is not None:
                out[lf.key] = [lo, hi]
        elif lf.kind == "bool":
            if one(lf.param) in ("yes", "no"):
                out[lf.key] = one(lf.param)
        elif one(lf.param) and (not known or one(lf.param) in known):
            out[lf.key] = one(lf.param)[:200]
    return out


def list_filter(
    request: Request, db: Any, ctx: ClubContext, perms: PermissionService, t: Any
) -> tuple[queries.AthleteFilter, list[ListFilter]]:
    """The list filter of the address, without what the viewer may not use."""
    params = _params(request)
    f = queries.restrict(queries.AthleteFilter.from_params(params), hidden_ui(db, ctx.actor))
    f.by_page = True
    queries.drop_unreadable(f, weight=perms.can_read(WEIGHT), documents=perms.can_read(DOCUMENTS))
    extra = module_filters(db, ctx, perms, t)
    f.extra = parse_extra(params, extra)
    return f, extra


# ---- chips: one per chosen value, each with the address without it --------------------


@dataclass(frozen=True)
class FilterChip:
    text: str
    href: str
    names: str  # the form controls it clears, space separated (for the script)
    value: str = ""
    dot: str | None = None


def _range_text(t: Any, lo: Any, hi: Any) -> str:
    if lo is not None and hi is not None:
        return f"{fmt_number(lo)}\u2013{fmt_number(hi)}"
    if lo is not None:
        return f"{t.gettext('athletes.filter.from')} {fmt_number(lo)}"
    return f"{t.gettext('athletes.filter.to')} {fmt_number(hi)}"


def build_chips(
    f: queries.AthleteFilter,
    t: Any,
    href: Callable[[Callable[[str, str], bool]], str],
    *,
    clubs: Sequence[Any],
    disciplines: Sequence[Any],
    groups: Sequence[Any],
    extra: Sequence[ListFilter],
) -> list[FilterChip]:
    """``href(drop)``: the list address without the parameters ``drop(name, value)``."""
    chips: list[FilterChip] = []

    def add(text: str, name: str, value: str = "", dot: str | None = None) -> None:
        names = name.split()
        if value:
            link = href(lambda n, v: n == name and v == value)
        else:
            link = href(lambda n, v: n in names)
        chips.append(FilterChip(text, link, name, value, dot))

    if f.q:
        add(t.gettext("athletes.chip.q", q=f.q), "q")
    if len(f.clubs) > 1:
        names = {c.id: c.label for c in clubs}
        names[queries.NO_CLUB] = t.gettext("athletes.clubs.none")
        for cid in f.clubs:
            if cid in names:
                add(t.gettext("athletes.chip.club", name=names[cid]), "club", cid)
    by_id = {d.id: d for d in disciplines}
    for did in f.disciplines:
        if did in by_id:
            add(by_id[did].name, "discipline", did, by_id[did].color)
    for s in f.statuses:
        status = t.gettext(f"athletes.status.{s}")
        add(t.gettext("athletes.chip.status", value=status), "status", s)
    if f.attire:
        attire = t.gettext(f"athletes.attire.{f.attire}")
        add(t.gettext("athletes.chip.attire", value=attire), "attire")
    by_key = {g.key: g for g in groups}
    for key in f.age_groups:
        if key in by_key:
            g = by_key[key]
            add(g.name or t.gettext(g.label_key), "age", key)
    if f.minor:
        add(
            t.gettext("athletes.filter.minors" if f.minor == "yes" else "athletes.filter.adults"),
            "minor",
        )
    if f.weight_min is not None or f.weight_max is not None:
        lo, hi = fmt_number(f.weight_min), fmt_number(f.weight_max)
        if f.weight_min is not None and f.weight_max is not None:
            text = t.gettext("athletes.chip.weight", min=lo, max=hi)
        elif f.weight_min is not None:
            text = t.gettext("athletes.chip.weight_from", min=lo)
        else:
            text = t.gettext("athletes.chip.weight_to", max=hi)
        add(text, "wmin wmax")
    if f.consent_missing:
        add(t.gettext("athletes.filter.consent_missing"), "consent")
    for lf in extra:
        value = f.extra.get(lf.key)
        if value in (None, "", []):
            continue
        label = t.gettext(lf.spec.label_key)
        options = dict(lf.options)
        if lf.kind == "multi":
            for v in value:
                text = t.gettext("athletes.chip.module", label=label, value=options.get(v, v))
                add(text, lf.param, v)
        elif lf.kind == "range":
            text = t.gettext("athletes.chip.module", label=label, value=_range_text(t, *value))
            add(text, f"{lf.param}.min {lf.param}.max")
        elif lf.kind == "bool":
            shown = t.gettext("common.yes" if value == "yes" else "common.no")
            add(t.gettext("athletes.chip.module", label=label, value=shown), lf.param)
        else:
            text = t.gettext("athletes.chip.module", label=label, value=options.get(value, value))
            add(text, lf.param)
    return chips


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
    extra: Sequence[ListFilter],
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
    rc = RunContext(db, ctx, t, today, perms=perms)
    for lf in extra:
        value = f.extra.get(lf.key)
        if value not in (None, "", []):
            stmt = lf.spec.apply(stmt, value, rc)
    return stmt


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
        if kw.get("panel"):
            params.append(("panel", "1"))
        return address(params)

    def without(drop: Callable[[str, str], bool]) -> str:
        return address(with_view([(n, v) for n, v in base if not drop(n, v)]))

    keep = [(n, v) for n, v in base if n in ("deleted", "left", "sort")]
    show_chips = queries.UI_FILTERS not in hidden
    chips = (
        build_chips(f, t, without, clubs=clubs, disciplines=disciplines, groups=groups, extra=extra)
        if show_chips
        else []
    )
    show_switch = (
        bool(clubs)
        and queries.UI_CLUB_TABS not in hidden
        and (ctx.actor.is_admin or len(clubs) >= 2)
    )
    club_tab = f.clubs[0] if len(f.clubs) == 1 else ("" if not f.clubs else None)
    if not show_switch:
        club_tab = None
    discipline_filter = "ui:athletes.filter.discipline" not in hidden
    return {
        "f": f,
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
        "chips": chips,
        "reset_url": address(with_view(keep)),
        "clubs": clubs,
        "no_clubs": no_clubs,
        "show_club_switch": show_switch,
        "club_url": club_url,
        "club_tab": club_tab,
        "no_club": queries.NO_CLUB,
        "disciplines": disciplines,
        "family_hint": discipline_filter and _has_families(db, ctx, disciplines),
        "age_groups": groups,
        "statuses": [s.value for s in AthleteStatus],
        "attires": [a.value for a in Attire],
        "module_filters": extra,
        "panel_open": request.query_params.get("panel") == "1",
        "panel_remembered": request.cookies.get(PANEL_COOKIE) == "1",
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
