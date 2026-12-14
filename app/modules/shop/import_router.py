"""Catalogue import pages ("/shop/import": upload, preview, apply) and its API."""

from __future__ import annotations

import base64
import binascii
from typing import Annotated, Any

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionService
from app.core.storage import StorageDep
from app.core.web.templating import PageDep
from app.modules.shop.importer import (
    COLUMNS,
    MAX_CSV_BYTES,
    ZIP_MAX_BYTES,
    CatalogueImporter,
    ImportReport,
    NoPhotos,
    Photos,
    ZipRefused,
    drop_staged,
    stage_zip,
    staged_zip,
)
from app.modules.shop.service import ITEM, ShopService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["shop"])


def require_import(perms: PermissionService) -> None:
    """The import creates and changes items: the write level of the catalogue."""
    perms.require(f"{ITEM}.create")
    perms.require(f"{ITEM}.update")


def _importer(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    storage: Any,
    settings: Settings,
    t: Translator,
) -> CatalogueImporter:
    return CatalogueImporter(ShopService(db, ctx, perms, storage, settings.max_upload_mb), t)


def audit(db: Any, report: ImportReport, source: str) -> None:
    s = report.summary
    record(
        db,
        "import",
        "shop_item",
        None,
        summary=(
            f"shop catalogue {source}: created={s['create']} updated={s['update']} "
            f"unchanged={s['same']} refused={s['error']}"
        ),
    )


def run(
    importer: CatalogueImporter, db: Any, data: bytes, photos: Photos, commit: bool, source: str
) -> ImportReport:
    """Preview, and with ``commit`` apply and commit; a dry run writes nothing."""
    report = importer.preview(data, photos)
    if commit and (report.count("create") or report.count("update")):
        importer.apply(report)
        audit(db, report, source)
        db.commit()
    else:
        db.rollback()
    return report


async def _upload(form: Any, name: str, limit: int) -> bytes | None:
    f = form.get(name)
    if isinstance(f, StarletteUpload) and f.filename:
        return (await f.read(limit + 1)) or None
    return None


def _page(
    page: Any,
    *,
    report: ImportReport | None = None,
    errors: dict[str, str] | None = None,
    payload: str = "",
    token: str = "",
    status_code: int = 200,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "shop/import.html",
        status_code=status_code,
        report=report,
        errors=errors or {},
        payload=payload,
        token=token,
        columns=COLUMNS,
        max_kb=MAX_CSV_BYTES // 1024,
        zip_mb=ZIP_MAX_BYTES // (1024 * 1024),
    )


@web.get("/shop/import")
def import_form(page: PageDep, perms: Perms) -> Response:
    require_import(perms)
    return _page(page)


@web.get("/shop/import/template.csv")
def import_template(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> Response:
    require_import(perms)
    body = "﻿" + _importer(db, ctx, perms, None, settings, page.t).template_csv()
    return Response(
        body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="shop-catalogue.csv"'},
    )


@web.post("/shop/import")
async def import_post(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    require_import(perms)
    importer = _importer(db, ctx, perms, storage, settings, page.t)
    form = await request.form()
    commit = form.get("commit") == "1"
    user = ctx.actor.user_id
    data = await _upload(form, "file", MAX_CSV_BYTES)
    if data is None:
        try:
            data = base64.b64decode(str(form.get("payload") or ""), validate=True)
        except (binascii.Error, ValueError):
            data = b""
    if not data:
        return _page(page, errors={"file": "shop.import.error.missing"}, status_code=422)
    payload = base64.b64encode(data).decode("ascii")
    token = str(form.get("token") or "")
    archive = await _upload(form, "photos", ZIP_MAX_BYTES)
    photos: Photos = NoPhotos()
    try:
        if archive is not None:
            photos = Photos.from_zip(archive)
            token = stage_zip(settings.data_dir, ctx.club_id, user, archive)
        elif token:
            kept = staged_zip(settings.data_dir, ctx.club_id, user, token)
            if kept is None:
                return _page(
                    page,
                    errors={"photos": "shop.import.zip.expired"},
                    payload=payload,
                    status_code=422,
                )
            photos = Photos.from_zip(kept)
    except ZipRefused as exc:
        db.rollback()
        try:
            report = importer.preview(data)
        except ValidationFailed as err:
            return _page(page, errors=err.errors, status_code=422)
        return _page(
            page, report=report, errors={"photos": exc.key}, payload=payload, status_code=422
        )
    try:
        report = run(importer, db, data, photos, commit, "page")
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, errors=exc.errors, status_code=422)
    if report.committed and token:
        drop_staged(settings.data_dir, ctx.club_id, user, token)
    return _page(page, report=report, payload="" if report.committed else payload, token=token)


@api.post("/shop/import")
async def api_import(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    file: Annotated[UploadFile, File(description="The catalogue CSV")],
    photos: Annotated[UploadFile | None, File(description="A zip of the photos")] = None,
    dry_run: Annotated[bool, Query()] = True,
) -> Response:
    """Import the catalogue from a CSV (and a zip of photos). ``dry_run=true`` (the
    default) only checks and reports what would change."""
    require_import(perms)
    importer = _importer(db, ctx, perms, storage, settings, get_translator(settings.default_locale))
    data = await file.read(MAX_CSV_BYTES + 1)
    archive = await photos.read(ZIP_MAX_BYTES + 1) if photos is not None else b""
    try:
        source = Photos.from_zip(archive) if archive else NoPhotos()
    except ZipRefused as exc:
        raise ValidationFailed({"photos": exc.key}) from None
    report = run(importer, db, data, source, not dry_run, "api")
    return JSONResponse(
        {
            "dry_run": dry_run,
            "committed": report.committed,
            "summary": report.summary,
            "ignored_columns": report.ignored,
            "photos_in_archive": report.photos,
            "rows": [
                {
                    "line": r.line,
                    "code": r.code,
                    "name": r.name,
                    "outcome": r.outcome,
                    "errors": r.errors,
                    "changes": [{"field": c.field, "old": c.old, "new": c.new} for c in r.changes],
                    "photo": r.photo or None,
                    "photo_state": r.photo_state or None,
                    "item_id": r.item_id,
                }
                for r in report.rows
            ],
        }
    )
