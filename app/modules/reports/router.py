"""Report builder: pick a dataset, filter, choose columns, preview, save templates, CSV."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import parse_qs, urlencode

from fastapi import Body, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionDenied
from app.core.reports import (
    PAGE_SIZE,
    PREVIEW_ALL,
    ReportEngine,
    ReportKind,
    ReportResult,
    ReportState,
    ResolvedDataset,
    format_value,
    to_cell,
    to_csv,
)
from app.core.watch import count_cards, count_export
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.reports.models import ReportTemplate
from app.modules.reports.service import ReportTemplateService

RESOURCE = "report"
CONTACTS = "athlete.contacts"  # a table with such a column is counted (app.core.watch)
ROWS = 25  # rows on a page of the web table; the API has its own default
web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/reports", tags=["reports"])


def _params(request: Request) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in request.query_params.multi_items():
        out.setdefault(k, []).append(v)
    return out


def _engine(page_t: Translator, db: Any, ctx: Any, perms: Any) -> ReportEngine:
    perms.require(f"{RESOURCE}.read")
    return ReportEngine(db, ctx, perms, page_t)


def _dataset(engine: ReportEngine, key: str | None) -> ResolvedDataset:
    datasets = engine.datasets()
    if not datasets:
        raise PermissionDenied(f"{RESOURCE}.read")
    if not key:
        return datasets[0]
    ds = next((d for d in datasets if d.key == key), None)
    if ds is None:
        raise HTTPException(status_code=404)
    return ds


def _kind(
    engine: ReportEngine, params: dict[str, list[str]]
) -> tuple[ReportKind, ResolvedDataset] | None:
    """The ready report ``k=<key>`` names; 404 for one the viewer is not offered."""
    key = (params.get("k") or [""])[0]
    if not key:
        return None
    found = next((x for x in engine.kinds() if x[0].key == key), None)
    if found is None:
        raise HTTPException(status_code=404)
    return found


def _resolve_state(
    engine: ReportEngine, params: dict[str, list[str]], templates: ReportTemplateService
) -> tuple[ResolvedDataset, ReportState, ReportTemplate | None]:
    """Query string wins; ``t=<id>`` loads a saved template, ``k=<key>`` a ready report,
    when no other state is given."""
    ready = _kind(engine, params)
    if ready is not None:
        kind, ds = ready
        if set(params) <= {"k", "ds", "p"}:
            state = kind.state(ds)
            state.page = ReportState.from_params(params, ds).page
        else:
            state = ReportState.from_params(params, ds)
        return ds, state, None
    tpl_id = (params.get("t") or [""])[0]
    tpl: ReportTemplate | None = None
    if tpl_id:
        tpl = templates.get(tpl_id)

    ds_key = (params.get("ds") or [""])[0] or (tpl.dataset if tpl else "")
    ds = _dataset(engine, ds_key)
    if tpl is not None and tpl.dataset == ds.key and set(params) <= {"t", "ds", "p"}:
        state = ReportState.from_dict(tpl.definition, ds)
        state.page = ReportState.from_params(params, ds).page
    else:
        state = ReportState.from_params(params, ds)
    return ds, state, tpl


def _state_query(
    state: ReportState,
    tpl: ReportTemplate | None = None,
    kind: ReportKind | None = None,
    **override: Any,
) -> str:
    params = state.to_params(**override)
    if kind is not None:
        params.append(("k", kind.key))
    if tpl is not None:
        params.append(("t", tpl.id))
    return urlencode(params)


def _builder_context(request: Request, page: Any, db: Any, ctx: Any, perms: Any) -> dict[str, Any]:
    engine = _engine(page.t, db, ctx, perms)
    templates = ReportTemplateService(db, ctx)
    ds, state, tpl = _resolve_state(engine, _params(request), templates)
    ready = _kind(engine, _params(request))
    kind = ready[0] if ready else None
    result = engine.run(ds, state, ROWS)
    chosen = [c.key for c in result.columns]
    # The filters of a ready report that stay in sight, in the order it names them.
    main = [f for k in (kind.filters if kind else ()) for f in ds.filters if f.key == k]
    groups = [
        (label, [f for f in filters if f not in main]) for label, filters in ds.filter_groups()
    ]
    start = kind.state(ds).filters if kind else {}
    return {
        "datasets": engine.datasets(),
        "ds": ds,
        "state": state,
        "tpl": tpl,
        "options": engine.options(ds),
        "kind": kind,
        "main_filters": main,
        "filter_groups": [(label, filters) for label, filters in groups if filters],
        "start_url": f"/reports?k={kind.key}" if kind else f"/reports?ds={ds.key}",
        # Something differs from what the page opened with: there is a way back.
        "changed": state.filters != start,
        "chosen_columns": chosen,
        "result": result,
        "rows": [
            [to_cell(v, c.kind, page.t) for c, v in zip(result.columns, values, strict=True)]
            for _o, values in result.rows
        ],
        "csv_query": urlencode(state.to_params(page=1)),
        "save_query": urlencode(state.to_params(page=1)),
        "sort_url": lambda key: (
            "/reports?"
            + _state_query(
                state, tpl, kind, sort=key, desc=(state.sort == key and not state.desc), page=1
            )
        ),
        "page_url": lambda n: "/reports?" + _state_query(state, tpl, kind, page=n),
        "active_filters": len(state.filters),
        "can_save": perms.can(f"{RESOURCE}.create"),
        "can_export": perms.can(f"{RESOURCE}.export"),
    }


# ---- web -------------------------------------------------------------------------------


@web.get("/reports")
def reports_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Without an address of its own the page is the list of ready reports."""
    if not request.query_params:
        engine = _engine(page.t, db, ctx, perms)
        _dataset(engine, None)  # refuses who has nothing to report on
        return page.render(
            "reports/start.html",
            kinds=[kind for kind, _ds in engine.kinds()],
            templates=ReportTemplateService(db, ctx).list(),
        )
    context = _builder_context(request, page, db, ctx, perms)
    if page.is_htmx and request.headers.get("HX-Target") == "report-results":
        context["oob"] = True
        return page.render("reports/_preview.html", **context)
    return page.render("reports/builder.html", **context)


@web.get("/reports/export.csv")
def reports_export(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    _confirmed: Confirmed,
) -> Response:
    engine = _engine(page.t, db, ctx, perms)
    perms.require(f"{RESOURCE}.export")
    ds, state, _tpl = _resolve_state(engine, _params(request), ReportTemplateService(db, ctx))
    result = engine.run(ds, state, PREVIEW_ALL)
    record(
        db,
        "export",
        "report",
        None,
        summary=f"{ds.key}.csv rows={result.total} cols={','.join(c.key for c in result.columns)}",
    )
    # People, not lines: a report on attendance has a line per training.
    count_export(db, len({getattr(r[0], "athlete_id", None) or r[0].id for r in result.rows}))
    db.commit()
    stamp = ctx.today().strftime("%Y%m%d")
    return Response(
        to_csv(result.columns, result.rows, page.t),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="report-{ds.key}-{stamp}.csv"'},
    )


@web.post("/reports/templates")
async def reports_save_template(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    engine = _engine(page.t, db, ctx, perms)
    perms.require(f"{RESOURCE}.create")
    form = await request.form()
    qs = str(form.get("state") or "")
    params = {k: v for k, v in parse_qs(qs, keep_blank_values=False).items()}
    ds = _dataset(engine, (params.get("ds") or [""])[0])
    state = ReportState.from_params(params, ds)
    state.page = 1
    try:
        tpl = ReportTemplateService(db, ctx).save(
            str(form.get("name") or ""), str(form.get("description") or ""), state
        )
    except ValidationFailed as e:
        key = next(iter(e.errors.values()))
        return redirect("/reports?" + qs, flash=("error", key))
    db.flush()
    db.commit()
    return redirect(f"/reports?t={tpl.id}", flash=("success", "reports.template.saved"))


@web.post("/reports/templates/{template_id}/delete")
def reports_delete_template(
    template_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = ReportTemplateService(db, ctx)
    svc.delete(svc.get(template_id))
    db.commit()
    return redirect("/reports", flash=("success", "reports.template.deleted"))


# ---- JSON API --------------------------------------------------------------------------


class ReportRunIn(BaseModel):
    dataset: str
    filters: dict[str, Any] = Field(default_factory=dict)
    columns: list[str] = Field(default_factory=list)
    sort: str = ""
    desc: bool = False
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=PAGE_SIZE, ge=1, le=500)


class ReportTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    dataset: str
    filters: dict[str, Any] = Field(default_factory=dict)
    columns: list[str] = Field(default_factory=list)
    sort: str = ""
    desc: bool = False


class ReportTemplateOut(BaseModel):
    id: str
    name: str
    description: str | None
    dataset: str
    definition: dict[str, Any]


def _tpl_out(t: ReportTemplate) -> ReportTemplateOut:
    return ReportTemplateOut(
        id=t.id, name=t.name, description=t.description, dataset=t.dataset, definition=t.definition
    )


def _api_t(settings: Any) -> Translator:
    return get_translator(settings.default_locale)


@api.get("/datasets")
def api_datasets(
    settings: SettingsDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[dict[str, Any]]:
    """Datasets, filters and columns available to the caller (already permission-filtered)."""
    t = _api_t(settings)
    engine = _engine(t, db, ctx, perms)
    opts_cache = {ds.key: engine.options(ds) for ds in engine.datasets()}
    return [
        {
            "key": ds.key,
            "label": t.gettext(ds.spec.label_key),
            "filters": [
                {
                    "key": f.key,
                    "label": t.gettext(f.label_key),
                    "kind": f.kind,
                    "options": [
                        {"value": v, "label": lbl} for v, lbl in opts_cache[ds.key].get(f.key, [])
                    ],
                }
                for f in ds.filters
            ],
            "columns": [
                {
                    "key": c.key,
                    "label": t.gettext(c.label_key),
                    "kind": c.kind,
                    "default": c.default,
                }
                for c in ds.columns
            ],
        }
        for ds in engine.datasets()
    ]


@api.get("/kinds")
def api_kinds(
    settings: SettingsDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[dict[str, Any]]:
    """The ready reports the caller is offered. ``filters`` and ``columns`` are what each
    starts with: send them to ``/run`` as they are or changed."""
    t = _api_t(settings)
    out = []
    for kind, ds in _engine(t, db, ctx, perms).kinds():
        state = kind.state(ds)
        out.append(
            {
                "key": kind.key,
                "label": t.gettext(kind.label_key),
                "about": t.gettext(kind.about_key),
                "dataset": ds.key,
                **state.to_dict(),
            }
        )
    return out


def _run_api(
    t: Translator, engine: ReportEngine, data: dict[str, Any], page_size: int
) -> tuple[ResolvedDataset, ReportResult]:
    ds = _dataset(engine, data["dataset"])
    state = ReportState.from_dict(data, ds)
    state.page = int(data.get("page") or 1)
    return ds, engine.run(ds, state, page_size)


@api.post("/run")
def api_run(
    settings: SettingsDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    body: Annotated[ReportRunIn, Body()],
) -> dict[str, Any]:
    t = _api_t(settings)
    engine = _engine(t, db, ctx, perms)
    ds, result = _run_api(t, engine, body.model_dump(), body.page_size)
    people = {getattr(r[0], "athlete_id", None) or r[0].id for r in result.rows}
    out = {
        "dataset": ds.key,
        "columns": [{"key": c.key, "label": t.gettext(c.label_key)} for c in result.columns],
        "rows": [
            {
                "id": ds.spec.row_id(obj),
                "cells": [format_value(v, t) for v in values],
            }
            for obj, values in result.rows
        ],
        "total": result.total,
        "page": result.page,
        "pages": result.pages,
        "truncated": result.truncated,
    }
    if any(c.resource == CONTACTS for c in result.columns):
        count_cards(db, people)
    return out


@api.get("/templates")
def api_templates(
    settings: SettingsDep, db: DbSession, ctx: ClubCtx, perms: Perms, dataset: str | None = None
) -> list[ReportTemplateOut]:
    _engine(_api_t(settings), db, ctx, perms)
    return [_tpl_out(t) for t in ReportTemplateService(db, ctx).list(dataset)]


@api.post("/templates", status_code=201)
def api_save_template(
    settings: SettingsDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    body: Annotated[ReportTemplateIn, Body()],
) -> ReportTemplateOut:
    engine = _engine(_api_t(settings), db, ctx, perms)
    perms.require(f"{RESOURCE}.create")
    ds = _dataset(engine, body.dataset)
    state = ReportState.from_dict(body.model_dump(), ds)
    tpl = ReportTemplateService(db, ctx).save(body.name, body.description, state)
    db.flush()
    db.commit()
    return _tpl_out(tpl)


@api.delete("/templates/{template_id}", status_code=204)
def api_delete_template(
    template_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = ReportTemplateService(db, ctx)
    svc.delete(svc.get(template_id))

    db.commit()
    return Response(status_code=204)
