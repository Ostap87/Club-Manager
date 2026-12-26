"""Printable A4 athlete sheet (tournament registration) — single and batch."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.storage import StorageDep
from app.core.watch import count_export
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep
from app.modules.athletes.extensions import SHEET_SECTION, SheetRow, SheetSection
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import CORE, DOCUMENTS, AgeGroupService
from app.modules.athletes.views import AthleteView, _service, _visible

web = APIRouter(include_in_schema=False)

MAX_SHEETS = 200


def _sections(
    db: Session,
    ctx: ClubContext,
    perms: PermissionService,
    a: Athlete,
    t: Any,
    tournament_id: str | None,
) -> list[tuple[SheetSection, list[SheetRow]]]:
    out = []
    for item in _visible(db, ctx, perms, SHEET_SECTION):
        if isinstance(item, SheetSection):
            rows = item.rows(db, ctx, a, t, tournament_id)
            if rows:
                out.append((item, rows))
    return sorted(out, key=lambda x: x[0].order)


def _render(
    page: Any,
    db: Session,
    ctx: ClubContext,
    perms: PermissionService,
    athletes: list[Athlete],
    tournament_id: str | None,
    auto_print: bool,
) -> Response:
    today = ctx.today()
    groups = AgeGroupService(db, ctx).groups()
    sheets = [
        {
            "v": AthleteView(a, today, perms, groups),
            "a": a,
            "sections": _sections(db, ctx, perms, a, page.t, tournament_id),
        }
        for a in athletes
    ]
    record(
        db,
        "export",
        "athlete",
        athletes[0].id if len(athletes) == 1 else None,
        summary=f"athlete sheet count={len(athletes)}",
    )
    count_export(db, len(athletes))
    db.commit()
    return page.render(
        "athletes/sheet.html",
        sheets=sheets,
        printed_on=today,
        auto_print=auto_print,
        back=f"/athletes/{athletes[0].id}" if len(athletes) == 1 else "/athletes",
    )


@web.get("/athletes/sheets")
def athlete_sheets(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    ids: Annotated[list[str], Query()],
    tournament: str | None = None,
    print_: Annotated[bool, Query(alias="print")] = False,
) -> Response:
    """Several sheets, one per page, in the order given (e.g. a tournament's entrants)."""
    perms.require(f"{CORE}.read")
    wanted = [i for x in ids for i in x.split(",") if i][:MAX_SHEETS]
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    found = {a.id: a for a in svc.repo.list(svc.repo.query().where(Athlete.id.in_(wanted)))}
    athletes = [found[i] for i in dict.fromkeys(wanted) if i in found]
    if not athletes:
        return page.render(
            "athletes/sheet.html", sheets=[], printed_on=ctx.today(), back="/athletes"
        )
    return _render(page, db, ctx, perms, athletes, tournament, print_)


@web.get("/athletes/{athlete_id}/consent-form")
def athlete_consent_form(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    """A printable consent form with the athlete filled in: one consent for the club's
    records and for publications; for a minor, signed by the guardian."""
    perms.require(f"{DOCUMENTS}.read")
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    a = svc.repo.get(athlete_id)
    view = AthleteView(a, ctx.today(), perms, AgeGroupService(db, ctx).groups())
    # The guardian who signs: the first parent / guardian, otherwise the emergency contact.
    guardian, relationship = a.emergency_name or "", a.emergency_relationship or ""
    first = next((p for p in view.parents if p.name), None)
    if first is not None:
        guardian = first.name or ""
        relationship = (
            page.t.gettext(f"athletes.parents.relation.{first.relation}") if first.relation else ""
        )
    record(db, "export", "athlete", a.id, summary="consent form")
    count_export(db, 1)
    db.commit()
    return page.render(
        "athletes/consent_form.html",
        a=a,
        v=view,
        guardian=guardian if view.can_contacts else "",
        relationship=relationship if view.can_contacts else "",
    )


@web.get("/athletes/{athlete_id}/sheet")
def athlete_sheet(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    tournament: str | None = None,
    print_: Annotated[bool, Query(alias="print")] = False,
) -> Response:
    perms.require(f"{CORE}.read")
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    return _render(page, db, ctx, perms, [svc.repo.get(athlete_id)], tournament, print_)
