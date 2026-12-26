"""Athlete CSV import: upload -> preview (dry run) -> commit; plus a JSON API."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Collection
from typing import Annotated, Any

from fastapi import Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionService
from app.core.storage import StorageDep
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep
from app.modules.athletes.importer import MAX_CSV_BYTES, AthleteImporter, ImportReport
from app.modules.athletes.service import CORE, AthleteService, MemberClubService

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athletes", tags=["athletes"])


def _importer(
    db: Any, ctx: ClubContext, perms: PermissionService, storage: Any, t: Translator
) -> AthleteImporter:
    return AthleteImporter(AthleteService(db, ctx, perms, storage), t)


def _audit(db: Any, report: ImportReport) -> None:
    s = report.summary
    record(
        db,
        "import",
        "athlete",
        None,
        summary=(
            f"athletes csv created={s['create']} proposed={s['propose']} "
            f"duplicates={s['duplicate']} errors={s['error']}"
        ),
    )


def _run(
    importer: AthleteImporter,
    db: Any,
    data: bytes,
    default_club: str | None,
    commit: bool,
    confirm: bool | Collection[int] = False,
) -> ImportReport:
    try:
        report = importer.run(data, default_club=default_club or None, confirm=confirm)
    except ValidationFailed:
        db.rollback()
        raise
    if commit and (report.count("create") or report.count("propose")):
        report.committed = True
        _audit(db, report)
        db.commit()
    else:
        db.rollback()  # dry run: nothing is stored and no events are dispatched
        for row in report.rows:
            row.athlete_id = None
    return report


def _page(
    page: Any,
    db: Any,
    ctx: ClubContext,
    importer: AthleteImporter,
    *,
    report: ImportReport | None = None,
    errors: dict[str, str] | None = None,
    payload: str = "",
    default_club: str = "",
    status_code: int = 200,
) -> Response:
    editable = importer.svc.editable_fields(create=True)
    clubs = MemberClubService(db, ctx).visible() if "member_club" in editable else []
    return page.render(
        "athletes/import.html",
        status_code=status_code,
        report=report,
        errors=errors or {},
        payload=payload,
        clubs=clubs,
        default_club=default_club,
        fields=[f for f in importer.fields() if f in editable],
        max_kb=MAX_CSV_BYTES // 1024,
    )


@web.get("/athletes/import")
def import_form(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    perms.require(f"{CORE}.create", allow_propose=True)
    return _page(page, db, ctx, _importer(db, ctx, perms, storage, page.t))


@web.get("/athletes/import/template.csv")
def import_template(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{CORE}.create", allow_propose=True)
    body = _importer(db, ctx, perms, None, page.t).template_csv()
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="athletes-template.csv"'},
    )


@web.post("/athletes/import")
async def import_preview(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    importer = _importer(db, ctx, perms, storage, page.t)
    perms.require(f"{CORE}.create", allow_propose=True)
    form = await request.form()
    default_club = str(form.get("default_club") or "")
    commit = form.get("commit") == "1"
    # The rows ticked as «Це інша людина» in the preview of the same file; the page sends
    # them in one field, because a form may have a thousand fields at most.
    ticked = (n for v in form.getlist("confirm_line") if isinstance(v, str) for n in v.split())
    lines = {int(v) for v in ticked if v.isdecimal() and len(v) < 10}
    upload = form.get("file")
    if hasattr(upload, "read") and not commit:
        data: bytes = await upload.read(MAX_CSV_BYTES + 1)  # type: ignore[union-attr]
    else:
        try:
            data = base64.b64decode(str(form.get("payload") or ""), validate=True)
        except (binascii.Error, ValueError):
            data = b""
    if not data:
        return _page(
            page,
            db,
            ctx,
            importer,
            errors={"file": "athletes.import.error.missing"},
            default_club=default_club,
            status_code=422,
        )
    try:
        report = _run(importer, db, data, default_club, commit, lines if commit else False)
    except ValidationFailed as exc:
        return _page(
            page, db, ctx, importer, errors=exc.errors, default_club=default_club, status_code=422
        )
    return _page(
        page,
        db,
        ctx,
        importer,
        report=report,
        payload="" if report.committed else base64.b64encode(data).decode("ascii"),
        default_club=default_club,
    )


@api.post("/import")
async def api_import(
    file: UploadFile,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    dry_run: Annotated[bool, Query()] = True,
    default_club: Annotated[str | None, Query()] = None,
    confirm_duplicate: Annotated[
        bool, Query(description="Import every possible duplicate as another person")
    ] = False,
    confirm_line: Annotated[
        list[int] | None, Query(description="Lines of the file to import as another person")
    ] = None,
) -> Response:
    """Import athletes from CSV. ``dry_run=true`` (default) only validates. A row with the
    phone, the e-mail or the name and birth date of an athlete of the club (a deleted one
    too) or of an earlier row has the outcome ``duplicate`` and is left out, unless
    ``confirm_line`` names its ``line`` or ``confirm_duplicate`` is true."""
    perms.require(f"{CORE}.create", allow_propose=True)
    t = get_translator(settings.default_locale)
    importer = _importer(db, ctx, perms, storage, t)
    data = await file.read(MAX_CSV_BYTES + 1)
    confirm = confirm_duplicate or set(confirm_line or ())
    report = _run(importer, db, data, default_club, commit=not dry_run, confirm=confirm)
    return JSONResponse(
        {
            "dry_run": dry_run,
            "committed": report.committed,
            "summary": report.summary,
            "columns": [
                {"header": c.header, "field": c.field, "allowed": c.allowed} for c in report.columns
            ],
            "rows": [
                {
                    "line": r.line,
                    "name": r.name,
                    "birth_date": r.birth_date,
                    "outcome": r.outcome,
                    "errors": r.errors,
                    "athlete_id": r.athlete_id,
                    "same_lines": r.same_lines,
                    **(
                        r.duplicates.payload()
                        if r.duplicates is not None
                        else {"duplicates": [], "hidden_match": False}
                    ),
                }
                for r in report.rows
            ],
        }
    )
