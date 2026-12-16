"""The athlete list and its CSV export."""

from __future__ import annotations

import math
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import PREVIEW_ALL, ReportEngine, ReportState, to_csv
from app.core.ui import hidden_ui
from app.core.web.templating import PageDep
from app.modules.athletes import queries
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


def _list_context(
    request: Request, db: Any, ctx: ClubContext, perms: PermissionService
) -> dict[str, Any]:
    f = queries.restrict(
        queries.AthleteFilter.from_params(_params(request)), hidden_ui(db, ctx.actor)
    )
    view = request.query_params.get("view", "grid")
    view = view if view in ("grid", "table") else "grid"
    try:
        page_no = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page_no = 1
    svc_repo = AthleteService(db, ctx, perms, None)  # type: ignore[arg-type]
    if f.deleted and ctx.actor.is_admin:
        stmt = svc_repo.repo.query(include_deleted=True).where(Athlete.deleted_at.is_not(None))
    else:
        f.deleted = False
        stmt = svc_repo.repo.query()
    today = ctx.today()
    groups = AgeGroupService(db, ctx).groups()
    stmt = queries.apply_filter(stmt, f, today, groups, contacts=perms.can_read(CONTACTS))
    total = svc_repo.repo.count(stmt)
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page_no = min(page_no, pages)
    rows = svc_repo.repo.list(stmt.limit(PAGE_SIZE).offset((page_no - 1) * PAGE_SIZE))
    base = f.to_params()
    clubs = list(MemberClubService(db, ctx).visible())

    def club_url(club_id: str | None) -> str:
        params = f.to_params(clubs=[club_id] if club_id else [])
        params.append(("view", view))
        return "/athletes?" + urlencode(params)

    def url(**kw: Any) -> str:
        params = f.to_params(**{k: v for k, v in kw.items() if k == "sort"})
        params.append(("view", kw.get("view", view)))
        page = kw.get("page", 1 if "sort" in kw else page_no)
        if page > 1:
            params.append(("page", str(page)))
        return "/athletes?" + urlencode(params)

    return {
        "f": f,
        "view": view,
        "athletes": [AthleteView(a, today, perms, groups) for a in rows],
        "total": total,
        "page_no": page_no,
        "pages": pages,
        "url": url,
        "query": urlencode(base),
        "clubs": clubs,
        "club_url": club_url,
        "club_tab": f.clubs[0] if len(f.clubs) == 1 else ("" if not f.clubs else None),
        "no_club": queries.NO_CLUB,
        "disciplines": _discipline_choices(db, ctx),
        "age_groups": groups,
        "statuses": [s.value for s in AthleteStatus],
        "attires": [a.value for a in Attire],
        "can_create": perms.decision(f"{CORE}.create") != Decision.DENY,
        "can_weight": perms.can_read(WEIGHT),
        "can_contacts": perms.can_read(CONTACTS),
        "can_documents": perms.can_read(DOCUMENTS),
        "can_export": perms.can(f"{CORE}.export"),
        "oob": False,
    }


# ---- web: list ------------------------------------------------------------------------


@web.get("/athletes")
def athletes_list(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{CORE}.read")
    context = _list_context(request, db, ctx, perms)
    if page.is_htmx and request.headers.get("HX-Target") == "results":
        context["oob"] = True
        return page.render("athletes/_results.html", **context)
    return page.render("athletes/list.html", **context)


@web.get("/athletes/export.csv")
def athletes_export(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """CSV of the current list filter; the full column choice lives in the report builder."""
    perms.require(f"{CORE}.export")
    engine = ReportEngine(db, ctx, perms, page.t)
    ds = engine.dataset("athletes")
    if ds is None:
        raise PermissionDenied(f"{CORE}.read")
    f = queries.restrict(
        queries.AthleteFilter.from_params(_params(request)), hidden_ui(db, ctx.actor)
    )
    state = ReportState.from_dict({"filters": report_filters(f)}, ds)
    state.columns = [c.key for c in ds.columns if c.key in EXPORT_COLUMNS]
    result = engine.run(ds, state, PREVIEW_ALL)
    record(db, "export", "athlete", None, summary=f"athletes.csv rows={result.total}")
    db.commit()
    stamp = ctx.today().strftime("%Y%m%d")
    return Response(
        to_csv(result.columns, result.rows, page.t),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="athletes-{stamp}.csv"'},
    )
