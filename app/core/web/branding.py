"""The club's logo: the picture itself and its upload on the page of club options.

``GET /branding/logo?v=...`` serves the logo as a PNG with a long private cache: the
logo of the club of the session, or, with nobody signed in, of the only club of the
installation (404 when there are several, or the club has no logo). It never takes a
club from the address: the logo of one club cannot be asked for from another.

``POST /admin/branding/logo`` (administrators only) takes a JPEG, PNG or WebP whose
longer side is at least 128 pixels and the plate under it, fits the picture whole into a
square (``app.core.storage.images.logo``) and keeps it through ``app.core.storage``
under ``<club_id>/branding/``. Without a file it changes only the plate of a logo that is
already there. ``POST /admin/branding/logo/delete`` removes the file, and the standard
mark returns. Both are recorded in the audit log (who and when; never the file).

A replaced or removed file is deleted once the change of ``Club.settings`` is committed,
and a new file is removed again when that change is given up
(``app.core.storage.put_for_row`` / ``delete_after_commit``).
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Any

from fastapi import File, Form, UploadFile
from fastapi.responses import Response

from app.core import branding
from app.core.admin.options import describe
from app.core.audit.service import record
from app.core.auth.deps import AdminActor, AdminArea, DbSession, OptionalAuth
from app.core.errors import ValidationFailed
from app.core.models import Club
from app.core.options import ClubOptions
from app.core.storage import StorageDep, delete_after_commit, new_key, put_for_row
from app.core.storage.images import logo as fit_logo
from app.core.storage.images import picture_headers
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)

CARD = "/admin/options#logo"
FIELD = "file"
# A year: the address changes with every new picture (``?v=``).
CACHE = "private, max-age=31536000, immutable"


@web.get(branding.LOGO_PATH)
def logo_file(db: DbSession, auth: OptionalAuth, storage: StorageDep) -> Response:
    if auth is not None:
        club_id = auth.session.club_id
        club = db.get(Club, club_id) if club_id else None
    else:
        club = branding.only_club(db)
    found = branding.stored_logo(club) if club is not None else None
    data = storage.get(found["key"]) if found is not None else None
    if data is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    headers = {"Cache-Control": CACHE, "X-Content-Type-Options": "nosniff"}
    headers |= picture_headers(data, "image/png")
    return Response(data, media_type="image/png", headers=headers)


def _club(db: DbSession, actor: AdminActor) -> Club:
    assert actor.club_id is not None
    club = db.get(Club, actor.club_id)
    assert club is not None
    return club


def _refused(page: Page, db: DbSession, club: Club, error: str) -> Response:
    """The page of club options again, with the reason under the file field; nothing
    was saved and the previous logo stays."""
    rows: dict[str, list[dict[str, Any]]] = {}
    for state in ClubOptions(db, club.id).states():
        row = describe(state, page.t)
        rows.setdefault(row["group"], []).append(row)
    groups = [{"label": label, "rows": members} for label, members in rows.items()]
    return page.render(
        "core/admin/options.html",
        status_code=422,
        option_groups=groups,
        tab="options",
        logo_error=error,
    )


def _read(upload: UploadFile, max_mb: int) -> bytes:
    # One byte over the limit is enough to refuse it; the rest is never read.
    return upload.file.read(max_mb * 1024 * 1024 + 1)


def _save(db: DbSession, club: Club, value: dict[str, Any] | None, action: str) -> None:
    before = branding.stored_logo(club)
    settings = {k: v for k, v in (club.settings or {}).items() if k != branding.SETTINGS_KEY}
    if value is not None:
        settings[branding.SETTINGS_KEY] = value
    club.settings = settings
    changes = {
        "logo": [before.get("v") if before else None, value.get("v") if value else None],
        "plate": [before.get("plate") if before else None, value.get("plate") if value else None],
    }
    record(db, action, "club.logo", club.id, changes=changes, club_id=club.id)


@web.post("/admin/branding/logo", dependencies=[AdminArea])
def logo_upload(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    storage: StorageDep,
    plate: Annotated[str, Form(max_length=8)] = "light",
    file: Annotated[UploadFile | None, File()] = None,
) -> Response:
    club = _club(db, actor)
    chosen: branding.Plate = "dark" if plate == "dark" else "light"
    before = branding.stored_logo(club)
    if file is None or not file.filename:
        if before is None:
            return _refused(page, db, club, "branding.logo.error.required")
        if before.get("plate") != chosen:
            _save(db, club, {**before, "plate": chosen}, "update")
            db.commit()
        return redirect(CARD, flash=("success", "common.saved"))
    try:
        png = fit_logo(_read(file, page.settings.max_upload_mb), max_mb=page.settings.max_upload_mb)
        key = new_key(club.id, branding.AREA, "png")
        put_for_row(db, storage, key, png)
    except ValidationFailed as e:
        return _refused(page, db, club, e.errors.get(FIELD) or "error.upload.not_image")
    version = hashlib.sha256(png).hexdigest()[:12]
    _save(db, club, {"key": key, "plate": chosen, "v": version}, "update")
    delete_after_commit(db, storage, [before["key"] if before is not None else None])
    db.commit()
    return redirect(CARD, flash=("success", "branding.logo.saved"))


@web.post("/admin/branding/logo/delete", dependencies=[AdminArea])
def logo_delete(db: DbSession, actor: AdminActor, storage: StorageDep) -> Response:
    club = _club(db, actor)
    before = branding.stored_logo(club)
    if before is not None:
        _save(db, club, None, "delete")
        delete_after_commit(db, storage, [before["key"]])
        db.commit()
    return redirect(CARD, flash=("success", "branding.logo.deleted"))
