"""Pages and API of the exchange module (``/exchange``, ``/api/v1/exchange``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, StorageDep
from app.core.web.release import APIRouter, off_the_loop
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.duplicates import CODE
from app.modules.athletes.schemas import DuplicateOut
from app.modules.exchange.package import PackageError
from app.modules.exchange.service import (
    CONFIRM,
    PENDING_MINUTES,
    RESOURCE,
    ExchangeService,
    ImportStopped,
    Preview,
    installation,
)
from app.modules.exchange.settings import ExchangeSettings

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/exchange", tags=["exchange"])


def _svc(
    db: Any, ctx: Any, perms: PermissionService, storage: Storage, t: Translator, settings: Any
) -> ExchangeService:
    return ExchangeService(db, ctx, perms, storage, t, settings)


async def _off_the_loop(work: Callable[..., Response], *args: Any) -> Response:
    """Run the blocking part of a page route in the thread pool. A route that reads a
    form must be ``async``, and whatever it then did itself (a package unpacked, an
    import of a hundred athletes, the page rendered) held the event loop: every other
    request waited. The request's database session is used by that one thread from
    here on; the route touches it no more (``app.modules.shop.import_router`` does the
    same)."""
    return await off_the_loop(work, *args)


def _attachment(name: str, data: bytes) -> Response:
    return Response(
        data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---- web: export ------------------------------------------------------------------------------


@web.get("/exchange")
def exchange_home(perms: Perms) -> Response:
    perms.require(f"{RESOURCE}.read")
    target = "/exchange/export" if perms.can(f"{RESOURCE}.export") else "/exchange/import"
    return RedirectResponse(target, status_code=303)


def _export_page(
    page: Page,
    svc: ExchangeService,
    *,
    params: dict[str, str],
    v: dict[str, Any],
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    from app.modules.athletes.service import DisciplineService

    athletes = svc.visible_athletes(**params)
    # The box stays ticked only while it is true: nobody of the list is left out.
    v["everyone"] = v["everyone"] and {a.id for a in athletes} <= set(v["athletes"])
    return page.render(
        "exchange/export.html",
        status_code=status_code,
        tab="export",
        can_export=svc.can_export(),
        can_import=svc.can_import(),
        athletes=athletes,
        params=params,
        clubs=svc.member_clubs(),
        disciplines=DisciplineService(svc.session, svc.ctx).list(active_only=True),
        groups=svc.column_groups(),
        importable=svc.importable_keys(),
        categories=svc.file_categories(),
        presets=svc.presets(),
        v=v,
        errors=errors or {},
    )


def _params(request: Request) -> dict[str, str]:
    q = request.query_params
    return {
        "q": q.get("q", "").strip(),
        "club": q.get("club", ""),
        "discipline": q.get("discipline", ""),
    }


@web.get("/exchange/export")
def export_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{RESOURCE}.read")
    svc = _svc(db, ctx, perms, storage, page.t, settings)
    params = _params(request)
    preset_id = request.query_params.get("preset", "")
    preset = next((p for p in svc.presets() if p.id == preset_id), None)
    v = {
        "athletes": [],
        "everyone": False,
        "columns": preset.columns if preset else ["full_name", "birth_date"],
        "files": preset.file_categories if preset else [],
        "preset": preset_id,
    }
    return _export_page(page, svc, params=params, v=v)


def _export_submitted(page: Page, svc_args: tuple[Any, ...], form: Any) -> Response:
    svc = _svc(*svc_args)
    v = {
        "athletes": [str(x) for x in form.getlist("athletes")],
        "everyone": form.get("everyone") == "1",
        "columns": [str(x) for x in form.getlist("columns")],
        "files": [str(x) for x in form.getlist("files")],
        "preset": "",
    }
    params = {k: str(form.get(k) or "") for k in ("q", "club", "discipline")}
    # Without scripts the box alone is sent: everybody the list holds now. With them the
    # people come along, and only those go: whoever was added since the page was opened
    # was never seen in the list.
    if v["everyone"] and not v["athletes"]:
        v["athletes"] = [a.id for a in svc.visible_athletes(**params)]
    if form.get("action") == "save_preset":
        try:
            svc.save_preset(str(form.get("preset_name") or ""), v["columns"], v["files"])
        except ValidationFailed as e:
            return _export_page(page, svc, params=params, v=v, errors=e.errors, status_code=422)
        return redirect("/exchange/export", flash=("success", "exchange.preset.saved"))
    passphrase = str(form.get("passphrase") or "")
    if passphrase and passphrase != str(form.get("passphrase_confirm") or ""):
        errors = {"passphrase_confirm": "exchange.error.passphrase_mismatch"}
        return _export_page(page, svc, params=params, v=v, errors=errors, status_code=422)
    try:
        name, data, _n = svc.export(v["athletes"], v["columns"], v["files"], passphrase or None)
    except ValidationFailed as e:
        return _export_page(page, svc, params=params, v=v, errors=e.errors, status_code=422)
    return _attachment(name, data)


@web.post("/exchange/export")
async def export_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    form = await request.form()
    return await _off_the_loop(
        _export_submitted, page, (db, ctx, perms, storage, page.t, settings), form
    )


@web.post("/exchange/presets/{preset_id}/delete")
def preset_delete(
    preset_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    _svc(db, ctx, perms, storage, page.t, settings).remove_preset(preset_id)
    return redirect("/exchange/export", flash=("success", "exchange.preset.removed"))


# ---- web: import ------------------------------------------------------------------------------


STOPPED = "exchange.import.stopped"  # the message of an import that could not go on
RETRY_AFTER = 10  # seconds a client should wait before it tries a stopped import again
# The token of a package whose import stopped, from the answer to "import" to the page
# that shows the package again. The token opens the parked package and must not travel
# in an address, so a cookie carries it over the redirect (as the link of a new
# invitation is carried, ``app.core.invitations.links``).
RESUME_COOKIE = "scm_exchange_resume"
RESUME_PATH = "/exchange/import"


def _keep_token(response: Response, settings: Any, token: str) -> None:
    response.set_cookie(
        RESUME_COOKIE,
        token,
        max_age=PENDING_MINUTES * 60,
        path=RESUME_PATH,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
    )


def _forget_token(request: Request, response: Response) -> Response:
    if request.cookies.get(RESUME_COOKIE):
        response.delete_cookie(RESUME_COOKIE, path=RESUME_PATH)
    return response


def _import_page(page: Page, svc: ExchangeService, **ctx: Any) -> Response:
    status_code = ctx.pop("status_code", 200)
    return page.render(
        "exchange/import.html",
        status_code=status_code,
        tab="import",
        can_export=svc.can_export(),
        can_import=svc.can_import(),
        targets=svc.target_clubs(),
        max_mb=svc.xsettings.max_package_mb,
        **ctx,
    )


@web.get("/exchange/import")
def import_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    new: int = 0,
) -> Response:
    """The upload form; or, after an import that stopped, its package again: the rows
    that were stored are marked, the rest can be imported (``new=1``: another package)."""
    perms.require(f"{RESOURCE}.read")
    svc = _svc(db, ctx, perms, storage, page.t, settings)
    token = request.cookies.get(RESUME_COOKIE)
    if token and not new and svc.can_import():
        try:
            preview = svc.preview(token)
        except PackageError:  # used up or expired since
            pass
        else:
            return _import_page(page, svc, preview=preview, stopped=preview.already_done)
    return _forget_token(request, _import_page(page, svc))


async def _read_upload(upload: Any, limit_mb: int) -> bytes:
    if not hasattr(upload, "read"):
        return b""
    data: bytes = await upload.read(limit_mb * 1024 * 1024 + 1)
    return data


def _uploaded(
    request: Request,
    page: Page,
    svc_args: tuple[Any, ...],
    data: bytes,
    file_name: str,
    passphrase: str,
) -> Response:
    svc = _svc(*svc_args)
    if not data:
        return _import_page(page, svc, error="exchange.error.file_missing", status_code=422)
    try:
        token, _package = svc.upload(data, file_name, passphrase)
        preview = svc.preview(token)
    except PackageError as e:
        return _import_page(page, svc, error=e.key, status_code=422)
    # Another package now: the one whose import stopped is no longer offered.
    return _forget_token(request, _import_page(page, svc, preview=preview))


@web.post("/exchange/import")
async def import_upload(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    if not await run_in_threadpool(perms.can, f"{RESOURCE}.create"):
        raise PermissionDenied(f"{RESOURCE}.create")
    form = await request.form()
    upload = form.get("file")
    data = await _read_upload(upload, ExchangeSettings().max_package_mb)
    return await _off_the_loop(
        _uploaded,
        request,
        page,
        (db, ctx, perms, storage, page.t, settings),
        data,
        str(getattr(upload, "filename", "") or ""),
        str(form.get("passphrase") or ""),
    )


def _committed(
    request: Request,
    page: Page,
    svc_args: tuple[Any, ...],
    token: str,
    actions: dict[str, str],
    columns: list[str],
    target: str | None,
    confirmed: list[str],
) -> Response:
    svc = _svc(*svc_args)
    try:
        counts = svc.commit(token, actions, columns, target, confirmed)
    except PackageError as e:
        return _import_page(page, svc, error=e.key, status_code=422)
    except ValidationFailed as e:
        try:
            preview: Preview = svc.preview(token)
        except PackageError as gone:  # finished by another request meanwhile, or expired
            return _import_page(page, svc, error=gone.key, status_code=422)
        status = 409 if CONFIRM in e.errors else 422
        return _import_page(page, svc, preview=preview, errors=e.errors, status_code=status)
    except ImportStopped:
        # The database was busy or gone. What was imported is stored and noted on the
        # package, which is kept. Nothing is rendered here: the session may be beyond
        # use and the objects of this request detached. A new request shows the package
        # again, with the rows that are stored marked and the rest to import.
        response = redirect(RESUME_PATH)
        _keep_token(response, svc_args[-1], token)  # the settings
        return response
    return _forget_token(request, _import_page(page, svc, result=counts))


@web.post("/exchange/import/commit")
async def import_commit(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    form = await request.form()
    actions = {
        k.removeprefix("action_"): str(val)
        for k, val in form.multi_items()
        if k.startswith("action_")
    }
    return await _off_the_loop(
        _committed,
        request,
        page,
        (db, ctx, perms, storage, page.t, settings),
        str(form.get("token") or ""),
        actions,
        [str(x) for x in form.getlist("columns")],
        str(form.get("target_member_club_id") or "") or None,
        str(form.get(CONFIRM) or "").split(),
    )


# ---- web: admin tab ---------------------------------------------------------------------------


@web.get("/admin/exchange")
def admin_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    actor: AdminActor,
) -> Response:
    svc = _svc(db, ctx, perms, storage, page.t, settings)
    inst = installation(db)
    db.commit()
    return page.render(
        "exchange/admin.html", tab="exchange", installation=inst, history=svc.history()
    )


# ---- API --------------------------------------------------------------------------------------


class ColumnOut(BaseModel):
    key: str
    label: str
    group: str
    importable: bool


class FileCategoryOut(BaseModel):
    key: str
    label: str
    sensitive: bool


class FieldsOut(BaseModel):
    columns: list[ColumnOut]
    file_categories: list[FileCategoryOut]


class AthleteOut(BaseModel):
    id: str
    name: str
    birth_date: str
    member_club_id: str | None


class ExportIn(BaseModel):
    athlete_ids: list[str] = Field(min_length=1, max_length=5000)
    columns: list[str] = Field(default_factory=list, max_length=200)
    file_categories: list[str] = Field(default_factory=list, max_length=20)
    passphrase: str | None = Field(default=None, max_length=1024)


class PresetIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    columns: list[str] = Field(default_factory=list, max_length=200)
    file_categories: list[str] = Field(default_factory=list, max_length=20)


class PresetOut(BaseModel):
    id: str
    name: str
    columns: list[str]
    file_categories: list[str]


class DiffOut(BaseModel):
    column: str
    label: str
    current: str
    incoming: str


class HandlerOut(BaseModel):
    key: str
    label: str
    status: str
    diff: list[DiffOut]


class RowOut(BaseModel):
    source_id: str
    name: str
    birth_date: str
    status: str
    match_id: str | None
    matched_by: str | None
    # "skip" when there are possible duplicates: another action says it is somebody else.
    default_action: str
    duplicates: list[DuplicateOut]
    hidden_match: bool
    same_rows: list[str]  # names of earlier rows of the package that look the same
    # The same for the action "create" on a row that matches an athlete: whom else it looks
    # like besides the match and those above.
    create_duplicates: list[DuplicateOut]
    create_hidden_match: bool
    create_same_rows: list[str]
    # To send in "confirm_duplicates" with another action than "skip"; "": nothing to confirm.
    confirm_token: str
    error: str | None
    handlers: list[HandlerOut]
    reference: dict[str, str]


class PreviewOut(BaseModel):
    token: str
    expires_at: str
    source_installation: dict[str, Any]
    exporter: str | None
    encrypted: bool
    importable_columns: list[str]
    rows: list[RowOut]


class CommitIn(BaseModel):
    token: str = Field(min_length=10, max_length=100)
    actions: dict[str, str] = Field(default_factory=dict)
    columns: list[str] = Field(default_factory=list, max_length=200)
    target_member_club_id: str | None = None
    confirm_duplicate: bool = Field(
        False, description="Every chosen row is another person than those it looks like"
    )
    confirm_duplicates: list[str] = Field(
        default_factory=list,
        max_length=5000,
        description="The confirm_token of the rows that are another person",
    )


class CountsOut(BaseModel):
    created: int
    updated: int
    proposed: int
    skipped: int
    errors: int


class InstallationOut(BaseModel):
    id: str


class ImportOut(BaseModel):
    id: str
    created_at: str
    source_installation_id: str
    source_name: str
    exporter_name: str | None
    file_name: str
    encrypted: bool
    counts: dict[str, int]


def _api_svc(
    db: Any, ctx: Any, perms: PermissionService, storage: Storage, settings: Any
) -> ExchangeService:
    return ExchangeService(
        db, ctx, perms, storage, get_translator(settings.default_locale), settings
    )


def _err(settings: Any, key: str, status: int = 422) -> JSONResponse:
    t = get_translator(settings.default_locale)
    return JSONResponse({"detail": t.gettext(key), "code": key}, status_code=status)


@api.get("/fields", response_model=FieldsOut)
def api_fields(
    db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep, settings: SettingsDep
) -> FieldsOut:
    perms.require(f"{RESOURCE}.read")
    svc = _api_svc(db, ctx, perms, storage, settings)
    importable = svc.importable_keys()
    return FieldsOut(
        columns=[
            ColumnOut(
                key=c.key,
                label=svc.t.gettext(c.label_key),
                group=svc.t.gettext(g.label_key),
                importable=c.key in importable,
            )
            for g in svc.column_groups()
            for c in g.columns
        ],
        file_categories=[
            FileCategoryOut(key=c.key, label=svc.t.gettext(c.label_key), sensitive=c.sensitive)
            for c in svc.file_categories()
        ],
    )


@api.get("/athletes", response_model=list[AthleteOut])
def api_athletes(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    q: str = "",
    club: str = "",
    discipline: str = "",
) -> list[AthleteOut]:
    perms.require(f"{RESOURCE}.read")
    svc = _api_svc(db, ctx, perms, storage, settings)
    return [
        AthleteOut(
            id=a.id,
            name=a.full_name,
            birth_date=a.birth_date.isoformat(),
            member_club_id=a.member_club_id,
        )
        for a in svc.visible_athletes(q=q, club=club, discipline=discipline)
    ]


@api.post("/export", responses={200: {"content": {"application/octet-stream": {}}}, 422: {}})
def api_export(
    body: ExportIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    svc = _api_svc(db, ctx, perms, storage, settings)
    try:
        name, data, _n = svc.export(
            body.athlete_ids, body.columns, body.file_categories, body.passphrase
        )
    except ValidationFailed as e:
        return JSONResponse({"detail": "invalid", "errors": e.errors}, status_code=422)
    return _attachment(name, data)


@api.get("/presets", response_model=list[PresetOut])
def api_presets(
    db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep, settings: SettingsDep
) -> list[PresetOut]:
    perms.require(f"{RESOURCE}.read")
    svc = _api_svc(db, ctx, perms, storage, settings)
    return [
        PresetOut(id=p.id, name=p.name, columns=p.columns, file_categories=p.file_categories)
        for p in svc.presets()
    ]


@api.post("/presets", response_model=PresetOut, status_code=201, responses={422: {}})
def api_preset_save(
    body: PresetIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response | PresetOut:
    svc = _api_svc(db, ctx, perms, storage, settings)
    try:
        p = svc.save_preset(body.name, body.columns, body.file_categories)
    except ValidationFailed as e:
        return JSONResponse({"detail": "invalid", "errors": e.errors}, status_code=422)
    return PresetOut(id=p.id, name=p.name, columns=p.columns, file_categories=p.file_categories)


@api.delete("/presets/{preset_id}", status_code=204)
def api_preset_delete(
    preset_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    _api_svc(db, ctx, perms, storage, settings).remove_preset(preset_id)
    return Response(status_code=204)


def _preview_out(svc: ExchangeService, p: Preview) -> PreviewOut:
    return PreviewOut(
        token=p.token,
        expires_at=p.upload.expires_at.isoformat(),
        source_installation=dict(p.manifest.get("source_installation") or {}),
        exporter=p.manifest.get("exporter"),
        encrypted=p.upload.encrypted,
        importable_columns=[k for k, _ in p.importable_columns],
        rows=[
            RowOut(
                source_id=r.source_id,
                name=r.name,
                birth_date=r.birth_date,
                status=r.status,
                match_id=r.match_id,
                matched_by=r.matched_by,
                default_action=r.default_action,
                duplicates=[
                    DuplicateOut.model_validate(m.payload())
                    for m in (r.duplicates.matches if r.duplicates else ())
                ],
                hidden_match=r.duplicates is not None and r.duplicates.hidden,
                same_rows=r.same_rows,
                create_duplicates=[
                    DuplicateOut.model_validate(m.payload())
                    for m in (r.create_duplicates.matches if r.create_duplicates else ())
                ],
                create_hidden_match=r.create_duplicates is not None and r.create_duplicates.hidden,
                create_same_rows=r.create_same_rows,
                confirm_token=r.confirm_token,
                error=r.error,
                handlers=[
                    HandlerOut(
                        key=h.handler.key,
                        label=svc.t.gettext(h.handler.label_key),
                        status=h.status,
                        diff=[
                            DiffOut(
                                column=d.column,
                                label=d.label,
                                current=d.current,
                                incoming=d.incoming,
                            )
                            for d in h.diff
                        ],
                    )
                    for h in r.handlers
                ],
                reference=dict(r.reference),
            )
            for r in p.rows
        ],
    )


@api.post("/import/preview", response_model=PreviewOut, responses={422: {}})
def api_import_preview(
    file: UploadFile,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    passphrase: Annotated[str, Form(max_length=1024)] = "",
) -> Response | PreviewOut:
    svc = _api_svc(db, ctx, perms, storage, settings)
    if not svc.can_import():
        raise PermissionDenied(f"{RESOURCE}.create")
    data = file.file.read(svc.xsettings.max_package_mb * 1024 * 1024 + 1)
    try:
        token, _pkg = svc.upload(data, file.filename or "", passphrase)
        return _preview_out(svc, svc.preview(token))
    except PackageError as e:
        return _err(settings, e.key)


@api.post("/import/commit", response_model=CountsOut, responses={409: {}, 422: {}, 503: {}})
def api_import_commit(
    body: CommitIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response | CountsOut:
    svc = _api_svc(db, ctx, perms, storage, settings)
    try:
        counts = svc.commit(
            body.token,
            body.actions,
            body.columns,
            body.target_member_club_id,
            True if body.confirm_duplicate else body.confirm_duplicates,
        )
    except PackageError as e:
        return _err(settings, e.key)
    except ValidationFailed as e:
        if CONFIRM in e.errors:  # nothing is imported: preview the package again
            return JSONResponse({"detail": CODE, "errors": e.errors}, status_code=409)
        return JSONResponse({"detail": "invalid", "errors": e.errors}, status_code=422)
    except ImportStopped as e:
        # 503: what was imported is stored, the package is kept. The same request can be
        # sent again later: the rows in "done" (id in the package -> outcome) are then
        # left alone, whatever its "actions" say, and "counts" go on from here.
        text = get_translator(settings.default_locale).gettext(STOPPED, n=e.imported)
        answer = {"detail": text, "code": STOPPED, "counts": e.counts, "done": e.done}
        return JSONResponse(answer, status_code=503, headers={"Retry-After": str(RETRY_AFTER)})
    return CountsOut(**counts)


@api.get("/installation", response_model=InstallationOut)
def api_installation(db: DbSession, perms: Perms) -> InstallationOut:
    perms.require(f"{RESOURCE}.read")
    inst = installation(db)
    db.commit()
    return InstallationOut(id=inst.id)


@api.get("/imports", response_model=list[ImportOut])
def api_imports(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    actor: AdminActor,
) -> list[ImportOut]:
    svc = _api_svc(db, ctx, perms, storage, settings)
    return [
        ImportOut(
            id=r.id,
            created_at=r.created_at.isoformat(),
            source_installation_id=r.source_installation_id,
            source_name=r.source_name,
            exporter_name=r.exporter_name,
            file_name=r.file_name,
            encrypted=r.encrypted,
            counts={k: int(v) for k, v in (r.counts or {}).items()},
        )
        for r in svc.history()
    ]
