"""Catalogue import pages ("/shop/import": upload, preview, apply) and its API.

The work of an import (unpacking, hashing, decoding photos, the database) never runs on
the event loop: the handlers hand it to the thread pool, so the rest of the application
keeps answering while a catalogue is checked.
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Annotated, Any, BinaryIO

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionService
from app.core.storage import StorageDep, StorageFull
from app.core.web.release import ReleasingRoute
from app.core.web.templating import PageDep, redirect
from app.modules.shop.importer import (
    COLUMNS,
    MAX_CSV_BYTES,
    CatalogueImporter,
    ImportReport,
    Seen,
    parse_seen,
)
from app.modules.shop.photos import MB, ZIP_MAX_BYTES, NoPhotos, Photos, ZipRefused
from app.modules.shop.service import ITEM, ShopService
from app.modules.shop.staging import drop_staged, purge_staged, stage_zip, staged_zip

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(tags=["shop"], route_class=ReleasingRoute)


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
            f"unchanged={s['same']} refused={s['error']} stock_changed={s['changed']}"
        ),
    )


def run(
    importer: CatalogueImporter,
    db: Any,
    data: bytes,
    photos: Photos,
    commit: bool,
    source: str,
    seen: Seen | None = None,
) -> ImportReport:
    """Check the file, and with ``commit`` write what it creates or changes and commit;
    a dry run writes nothing. ``seen``: the numbers left as the preview showed them.
    Whatever fails, the transaction is rolled back here: that is also what removes the
    photo files written for it."""
    try:
        report = importer.run(data, photos, write=commit, seen_stock=seen if commit else None)
        if report.applied:
            audit(db, report, source)
            db.commit()
            report.committed = True
        else:
            db.rollback()
    except BaseException:
        db.rollback()
        raise
    return report


def _stream(form: FormData, name: str) -> BinaryIO | None:
    """The uploaded file of a form field as a file to read from (it is on the disk or
    in memory already; reading it does not need the event loop), None when none came."""
    f = form.get(name)
    if isinstance(f, StarletteUpload) and f.filename:
        return f.file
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
        seen=json.dumps(report.seen) if report is not None else "",
        columns=COLUMNS,
        max_kb=MAX_CSV_BYTES // 1024,
        zip_mb=ZIP_MAX_BYTES // MB,
    )


@web.get("/shop/import")
def import_form(page: PageDep, perms: Perms, settings: SettingsDep) -> Response:
    require_import(perms)
    purge_staged(settings.data_dir)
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


def _import_page(
    page: Any,
    db: Any,
    ctx: ClubContext,
    importer: CatalogueImporter,
    settings: Settings,
    *,
    table: BinaryIO | None,
    archive: BinaryIO | None,
    payload: str,
    token: str,
    commit: bool,
    seen: str,
) -> Response:
    """One step of the page: a preview, a preview with photos, or "apply". The archive
    of photos waits between the steps under a token; this user's previous archive never
    outlives the step that no longer refers to it."""
    data_dir, club, user = settings.data_dir, ctx.club_id, ctx.actor.user_id
    purge_staged(data_dir)
    if table is not None:
        data = table.read(MAX_CSV_BYTES + 1)
    else:
        try:
            data = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            data = b""
    if not data:
        drop_staged(data_dir, club, user)
        return _page(page, errors={"file": "shop.import.error.missing"}, status_code=422)
    payload = base64.b64encode(data).decode("ascii")
    photos: Photos = NoPhotos()
    refused = ""
    try:
        if archive is not None:
            token = ""
            drop_staged(data_dir, club, user)  # a new archive replaces the one kept
            photos = Photos.from_zip(archive)
            token = stage_zip(settings, club, user, archive, archive.seek(0, 2))
        elif token:
            kept = staged_zip(data_dir, club, user, token)
            if kept is None:
                errors = {"photos": "shop.import.zip.expired"}
                return _page(page, errors=errors, payload=payload, status_code=422)
            photos = Photos.from_zip(kept)
        else:
            drop_staged(data_dir, club, user)  # a preview from the start: nothing is kept
    except ZipRefused as exc:
        refused = exc.key
    except StorageFull:
        refused = "storage.error.disk_full"
    if refused:
        # The table is still shown, without the photos, next to what is wrong with them.
        photos.close()
        photos, token, commit = NoPhotos(), "", False
        drop_staged(data_dir, club, user)
    try:
        report = run(importer, db, data, photos, commit, "page", parse_seen(seen))
    except ValidationFailed as exc:
        photos.close()
        drop_staged(data_dir, club, user)
        return _page(page, errors=exc.errors, status_code=422)
    finally:
        photos.close()
    if report.committed and not report.count("changed"):
        # Otherwise the rest of the file can be looked at once more, photos and all.
        drop_staged(data_dir, club, user)
        payload = token = ""
    return _page(
        page,
        report=report,
        errors={"photos": refused} if refused else None,
        payload=payload,
        token=token,
        status_code=422 if refused else 200,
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
    return await run_in_threadpool(  # type: ignore[no-any-return]
        _import_page,
        page,
        db,
        ctx,
        importer,
        settings,
        table=_stream(form, "file"),
        archive=_stream(form, "photos"),
        payload=str(form.get("payload") or ""),
        token=str(form.get("token") or ""),
        commit=form.get("commit") == "1",
        seen=str(form.get("seen") or ""),
    )


@web.post("/shop/import/cancel")
def import_cancel(ctx: ClubCtx, perms: Perms, settings: SettingsDep) -> Response:
    """ "Cancel" on the preview: the archive kept for "apply" is removed at once."""
    require_import(perms)
    drop_staged(settings.data_dir, ctx.club_id, ctx.actor.user_id)
    return redirect("/shop/import")


@api.post("/shop/import")
def api_import(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    file: Annotated[UploadFile, File(description="The catalogue CSV")],
    photos: Annotated[UploadFile | None, File(description="A zip of the photos")] = None,
    dry_run: Annotated[bool, Query()] = True,
    stock_seen: Annotated[
        str | None,
        Form(
            description="stock_seen of the dry run, as JSON: rows whose stock changed since "
            'are not written (outcome "changed")'
        ),
    ] = None,
) -> Response:
    """Import the catalogue from a CSV (and a zip of photos). ``dry_run=true`` (the
    default) only checks and reports what would change."""
    # Not ``async``: FastAPI runs it in the thread pool, and the uploads are read from
    # the files they were received into.
    require_import(perms)
    importer = _importer(db, ctx, perms, storage, settings, get_translator(settings.default_locale))
    data = file.file.read(MAX_CSV_BYTES + 1)
    source: Photos = NoPhotos()
    if photos is not None and photos.file.seek(0, 2) > 0:
        try:
            source = Photos.from_zip(photos.file)
        except ZipRefused as exc:
            raise ValidationFailed({"photos": exc.key}) from None
    with source:
        seen = None if stock_seen is None else parse_seen(stock_seen)
        report = run(importer, db, data, source, not dry_run, "api", seen)
    return JSONResponse(
        {
            "dry_run": dry_run,
            "committed": report.committed,
            "summary": report.summary,
            "stock_seen": report.seen,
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
