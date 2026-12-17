"""CSV of hand-picked athletes: one athlete from the profile, or a personal selection.

A user adds athletes to their selection one by one (from the profiles), chooses the
columns once and downloads one CSV. The columns are those of the report dataset
``athletes``, so every module's columns are available and each needs its own read
permission. Everything here needs ``athlete.export``.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import (
    PREVIEW_ALL,
    ReportEngine,
    ReportResult,
    ReportState,
    ResolvedDataset,
    to_csv,
)
from app.core.tenancy import NotFound
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.models import Athlete, AthleteBasketItem
from app.modules.athletes.reports import EXPORT_COLUMNS
from app.modules.athletes.service import CORE, AthleteRepository

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athletes", tags=["athletes"])

MAX_ITEMS = 500
COLUMNS_COOKIE = "scm_csv_columns"
EXPORT = f"{CORE}.export"


class Basket:
    """The current user's selection in the current club."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        perms.require(EXPORT)
        if not ctx.actor.user_id:
            raise PermissionDenied(EXPORT)
        self.session = session
        self.ctx = ctx
        self.user_id = ctx.actor.user_id
        self.repo = AthleteRepository(session, ctx)

    def _mine(self) -> Any:
        return (AthleteBasketItem.user_id == self.user_id) & (
            AthleteBasketItem.club_id == self.ctx.club_id
        )

    def athletes(self) -> list[Athlete]:
        """Athletes of the selection the user may still see, in the order they were added."""
        stmt = (
            self.repo.query()
            .join(AthleteBasketItem, AthleteBasketItem.athlete_id == Athlete.id)
            .where(self._mine())
            .order_by(None)
            .order_by(AthleteBasketItem.created_at, AthleteBasketItem.id)
        )
        return list(self.session.scalars(stmt).unique())

    def ids(self) -> list[str]:
        return [a.id for a in self.athletes()]

    def count(self) -> int:
        return len(self.ids())

    def has(self, athlete_id: str) -> bool:
        return athlete_id in self.ids()

    def add(self, athlete_id: str) -> bool:
        """False when the athlete was already there."""
        athlete = self.repo.get(athlete_id)  # NotFound for an athlete the user cannot see
        exists = self.session.scalar(
            select(AthleteBasketItem.id).where(
                self._mine(), AthleteBasketItem.athlete_id == athlete.id
            )
        )
        if exists is not None:
            return False
        total = self.session.scalar(
            select(func.count()).select_from(AthleteBasketItem).where(self._mine())
        )
        if (total or 0) >= MAX_ITEMS:
            raise ValidationFailed({"form": "athletes.csv.error.full"})
        self.session.add(
            AthleteBasketItem(club_id=self.ctx.club_id, user_id=self.user_id, athlete_id=athlete.id)
        )
        return True

    def remove(self, athlete_id: str) -> None:
        self.session.execute(
            delete(AthleteBasketItem).where(
                self._mine(), AthleteBasketItem.athlete_id == athlete_id
            )
        )

    def clear(self) -> None:
        self.session.execute(delete(AthleteBasketItem).where(self._mine()))


def basket_state(
    session: Session, ctx: ClubContext, perms: PermissionService, athlete_id: str
) -> dict[str, Any]:
    """For the profile: may the user export, is this athlete picked, how many are."""
    if not perms.can(EXPORT) or not ctx.actor.user_id:
        return {"can_export": False, "in_basket": False, "basket_count": 0}
    ids = Basket(session, ctx, perms).ids()
    return {"can_export": True, "in_basket": athlete_id in ids, "basket_count": len(ids)}


def _dataset(engine: ReportEngine) -> ResolvedDataset:
    ds = engine.dataset("athletes")
    if ds is None:
        raise PermissionDenied(f"{CORE}.read")
    return ds


def _default_columns(ds: ResolvedDataset, remembered: str | None) -> list[str]:
    keys = [c.key for c in ds.columns]
    saved = [k for k in (remembered or "").split(",") if k in keys]
    return saved or [k for k in keys if k in EXPORT_COLUMNS]


def _export(
    engine: ReportEngine, ds: ResolvedDataset, ids: list[str], columns: list[str]
) -> ReportResult:
    known = [c.key for c in ds.columns if c.key in set(columns)]
    errors: dict[str, str] = {}
    if not ids:
        errors["form"] = "athletes.csv.error.empty"
    elif not known:
        errors["columns"] = "athletes.csv.error.columns"
    if errors:
        raise ValidationFailed(errors)
    state = ReportState.from_dict({"filters": {}}, ds)
    state.columns = known
    result = engine.run(ds, state, PREVIEW_ALL, restrict=lambda s: s.where(Athlete.id.in_(ids)))
    # Keep the order in which the athletes were picked.
    order = {aid: i for i, aid in enumerate(ids)}
    result.rows.sort(key=lambda r: order.get(r[0].id, len(order)))
    return result


def _csv_response(
    session: Session,
    result: ReportResult,
    t: Any,
    today: date,
    *,
    single: bool,
    columns: list[str],
) -> Response:
    record(
        session,
        "export",
        "athlete",
        result.rows[0][0].id if single and result.rows else None,
        summary=f"athletes-selection.csv rows={result.total} columns={len(result.columns)}",
    )
    session.commit()
    stamp = today.strftime("%Y%m%d")
    name = f"athlete-{stamp}.csv" if single else f"athletes-selection-{stamp}.csv"
    response = Response(
        to_csv(result.columns, result.rows, t),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
    # Remember the choice of columns for the next file.
    response.set_cookie(
        COLUMNS_COOKIE,
        ",".join(columns)[:3500],
        max_age=365 * 24 * 3600,
        httponly=True,
        samesite="lax",
    )
    return response


# ---- web ------------------------------------------------------------------------------


def _page(
    request: Request,
    page: Any,
    db: Session,
    ctx: ClubContext,
    perms: PermissionService,
    athlete_id: str,
    *,
    status: int = 200,
    errors: dict[str, str] | None = None,
    chosen: list[str] | None = None,
) -> Response:
    basket = Basket(db, ctx, perms)
    ds = _dataset(ReportEngine(db, ctx, perms, page.t))
    single = basket.repo.get(athlete_id) if athlete_id else None
    response: Response = page.render(
        "athletes/csv.html",
        status_code=status,
        single=single,
        athletes=[single] if single is not None else basket.athletes(),
        columns=ds.columns,
        chosen=set(
            chosen
            if chosen is not None
            else _default_columns(ds, request.cookies.get(COLUMNS_COOKIE))
        ),
        errors=errors or {},
    )
    return response


@web.get("/athletes/csv")
def csv_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    a: Annotated[str, Query()] = "",
) -> Response:
    return _page(request, page, db, ctx, perms, a)


@web.post("/athletes/csv")
async def csv_download(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    form = await request.form()
    athlete_id = str(form.get("a") or "")
    columns = [str(c) for c in form.getlist("columns")]
    basket = Basket(db, ctx, perms)
    ids = [basket.repo.get(athlete_id).id] if athlete_id else basket.ids()
    engine = ReportEngine(db, ctx, perms, page.t)
    try:
        result = _export(engine, _dataset(engine), ids, columns)
    except ValidationFailed as e:
        return _page(
            request, page, db, ctx, perms, athlete_id, status=422, errors=e.errors, chosen=columns
        )
    return _csv_response(db, result, page.t, ctx.today(), single=bool(athlete_id), columns=columns)


def _back(request_next: str, athlete_id: str) -> str:
    return "/athletes/csv" if request_next == "csv" else f"/athletes/{athlete_id}"


@web.post("/athletes/csv/clear")
def csv_clear(db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    Basket(db, ctx, perms).clear()
    db.commit()
    return redirect("/athletes/csv", flash=("success", "athletes.csv.flash.cleared"))


SELECT_MAX = 100  # ids per request: a page of the list holds 24


@web.post("/athletes/csv/select")
async def csv_select(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The checkboxes of the athlete list: ``a`` repeated, ``on=1`` adds, without it
    removes. Answers with the header link of the selection and its count (out of band)."""
    form = await request.form()
    ids = list(dict.fromkeys(str(a) for a in form.getlist("a") if a))[:SELECT_MAX]
    on = form.get("on") == "1"
    basket = Basket(db, ctx, perms)
    skipped = 0
    try:
        for athlete_id in ids:
            if on:
                try:
                    basket.add(athlete_id)
                except NotFound:
                    # Deleted, moved out of the coach's clubs, or never theirs: the rest
                    # of the page is still added.
                    skipped += 1
            else:
                basket.remove(athlete_id)
    except ValidationFailed as e:
        db.rollback()
        response = page.render(
            "athletes/_basket_button.html", status_code=422, basket_count=basket.count(), oob=True
        )
        return page.toast(response, e.errors["form"], level="error")
    db.commit()
    response = page.render("athletes/_basket_button.html", basket_count=basket.count(), oob=True)
    if skipped:
        return page.toast(response, "athletes.csv.skipped", level="warning", count=skipped)
    return response


@web.post("/athletes/{athlete_id}/csv-selection")
async def csv_add(
    athlete_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    form = await request.form()
    try:
        Basket(db, ctx, perms).add(athlete_id)
    except ValidationFailed as e:
        db.rollback()
        return redirect(f"/athletes/{athlete_id}", flash=("error", e.errors["form"]))
    db.commit()
    return redirect(
        _back(str(form.get("next") or ""), athlete_id),
        flash=("success", "athletes.csv.flash.added"),
    )


@web.post("/athletes/{athlete_id}/csv-selection/remove")
async def csv_remove(
    athlete_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    form = await request.form()
    Basket(db, ctx, perms).remove(athlete_id)
    db.commit()
    return redirect(
        _back(str(form.get("next") or ""), athlete_id),
        flash=("success", "athletes.csv.flash.removed"),
    )


# ---- API ------------------------------------------------------------------------------


class SelectionAthlete(BaseModel):
    id: str
    name: str


class SelectionOut(BaseModel):
    count: int
    athletes: list[SelectionAthlete]


class ColumnOut(BaseModel):
    key: str
    label: str


def _selection(basket: Basket) -> SelectionOut:
    rows = basket.athletes()
    return SelectionOut(
        count=len(rows), athletes=[SelectionAthlete(id=a.id, name=a.full_name) for a in rows]
    )


@api.get("/selection", response_model=SelectionOut)
def api_selection(db: DbSession, ctx: ClubCtx, perms: Perms) -> SelectionOut:
    """The current user's selection of athletes for a CSV file."""
    return _selection(Basket(db, ctx, perms))


@api.get("/selection/columns", response_model=list[ColumnOut])
def api_selection_columns(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[ColumnOut]:
    Basket(db, ctx, perms)
    ds = _dataset(ReportEngine(db, ctx, perms, page.t))
    return [ColumnOut(key=c.key, label=page.t.gettext(c.label_key)) for c in ds.columns]


@api.get("/selection/export.csv")
def api_selection_csv(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    columns: Annotated[list[str] | None, Query()] = None,
    athlete_id: Annotated[str, Query()] = "",
) -> Response:
    """CSV of the selection, or of one athlete with ``athlete_id``. ``columns`` are keys
    from ``/selection/columns``."""
    basket = Basket(db, ctx, perms)
    ids = [basket.repo.get(athlete_id).id] if athlete_id else basket.ids()
    engine = ReportEngine(db, ctx, perms, page.t)
    cols = columns or []
    result = _export(engine, _dataset(engine), ids, cols)
    return _csv_response(db, result, page.t, ctx.today(), single=bool(athlete_id), columns=cols)


@api.put("/selection/{athlete_id}", response_model=SelectionOut)
def api_selection_add(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> SelectionOut:
    basket = Basket(db, ctx, perms)
    basket.add(athlete_id)
    db.commit()
    return _selection(basket)


@api.delete("/selection/{athlete_id}", response_model=SelectionOut)
def api_selection_remove(
    athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> SelectionOut:
    basket = Basket(db, ctx, perms)
    basket.remove(athlete_id)
    db.commit()
    return _selection(basket)


@api.delete("/selection", response_model=SelectionOut)
def api_selection_clear(db: DbSession, ctx: ClubCtx, perms: Perms) -> SelectionOut:
    basket = Basket(db, ctx, perms)
    basket.clear()
    db.commit()
    return _selection(basket)
