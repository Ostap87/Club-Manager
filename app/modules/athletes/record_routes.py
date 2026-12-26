"""Generic web + JSON routes for athlete-linked records (see :mod:`records`).

Modules call :func:`mount_record_routes` with their service factory and schemas to get:

* web: ``POST /athletes/{id}/<path>`` (add), ``POST /athletes/{id}/<path>/{rid}`` (edit),
  ``POST /athletes/{id}/<path>/{rid}/delete`` (admin soft delete); all redirect back to
  the profile anchor with a flash message;
* API: ``GET/POST /api/v1/athletes/{id}/<path>``, ``PATCH/DELETE .../{rid}``. Writes by a
  coach with the *propose* level return HTTP 202 with a change request.

``out(record, today)`` turns a record into what the API answers; ``today`` is the club's
day (``ctx.today()``), for what depends on it ("active", "the fee is due").

This file intentionally does not use ``from __future__ import annotations``: route
signatures are built from closure variables (the module's schemas), which FastAPI must be
able to evaluate at definition time.
"""

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.web.release import APIRouter
from app.core.web.templating import redirect
from app.modules.athletes.records import RecordService, Saved
from app.modules.athletes.schemas import ProposalOut


def _proposal(saved: Saved[Any], athlete_id: str, fields: list[str]) -> JSONResponse:
    assert saved.change is not None
    body = ProposalOut(
        change_id=saved.change.id,
        status=saved.change.status,
        applied=[],
        proposed=fields,
        athlete_id=athlete_id,
    )
    return JSONResponse(body.model_dump(mode="json"), status_code=202)


def form_values(form: Any) -> dict[str, Any]:
    """Flatten form data; repeated keys become lists, files are skipped."""
    out: dict[str, Any] = {}
    for key, value in form.multi_items():
        if not isinstance(value, str):
            continue
        if key in out:
            prev = out[key]
            out[key] = [*prev, value] if isinstance(prev, list) else [prev, value]
        else:
            out[key] = value
    return out


def mount_record_routes(
    web: APIRouter,
    api: APIRouter,
    *,
    path: str,
    factory: Callable[[Session, ClubContext], RecordService[Any]],
    anchor: str,
    flash_prefix: str,
    schema_in: type[BaseModel],
    schema_out: type[BaseModel],
    out: Callable[[Any, date], Mapping[str, Any]],
    tag: str,
) -> None:
    base = f"/athletes/{{athlete_id}}/{path}"

    def back(athlete_id: str, kind: str, key: str) -> Response:
        return redirect(f"/athletes/{athlete_id}#{anchor}", flash=(kind, key))

    def done(db: Session, athlete_id: str, saved: Saved[Any]) -> Response:
        db.commit()
        if saved.proposed:
            return back(athlete_id, "info", "athletes.flash.proposed")
        return back(athlete_id, "success", f"{flash_prefix}.flash.saved")

    def invalid(db: Session, athlete_id: str, exc: ValidationFailed) -> Response:
        db.rollback()
        return back(athlete_id, "error", next(iter(exc.errors.values())))

    # ---- web ----------------------------------------------------------------------

    async def web_create(
        athlete_id: str, request: Request, db: DbSession, ctx: ClubCtx
    ) -> Response:
        svc = factory(db, ctx)
        a = svc.athlete(athlete_id)
        try:
            saved = svc.create(a, form_values(await request.form()))
        except ValidationFailed as exc:
            return invalid(db, a.id, exc)
        return done(db, a.id, saved)

    async def web_update(
        athlete_id: str, record_id: str, request: Request, db: DbSession, ctx: ClubCtx
    ) -> Response:
        svc = factory(db, ctx)
        a = svc.athlete(athlete_id)
        obj = svc.get(record_id, a)
        try:
            saved = svc.update(obj, form_values(await request.form()))
        except ValidationFailed as exc:
            return invalid(db, a.id, exc)
        return done(db, a.id, saved)

    def web_delete(
        athlete_id: str, record_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx
    ) -> Response:
        svc = factory(db, ctx)
        a = svc.athlete(athlete_id)
        svc.delete(svc.get(record_id, a))
        db.commit()
        return back(a.id, "success", f"{flash_prefix}.flash.deleted")

    web.add_api_route(base, web_create, methods=["POST"])
    web.add_api_route(f"{base}/{{record_id}}", web_update, methods=["POST"])
    web.add_api_route(f"{base}/{{record_id}}/delete", web_delete, methods=["POST"])

    # ---- API ----------------------------------------------------------------------

    def api_list(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[Any]:
        svc = factory(db, ctx)
        svc.perms.require(f"{svc.resource}.read")
        a = svc.athlete(athlete_id)
        today = ctx.today()
        return [schema_out.model_validate(out(r, today)) for r in svc.for_athlete(a)]

    def api_create(athlete_id: str, body: schema_in, db: DbSession, ctx: ClubCtx) -> Response:  # type: ignore[valid-type]
        svc = factory(db, ctx)
        a = svc.athlete(athlete_id)
        raw = body.model_dump(exclude_unset=True)
        saved = svc.create(a, raw)
        db.commit()
        if saved.proposed:
            return _proposal(saved, a.id, sorted(raw))
        data = schema_out.model_validate(out(saved.record, ctx.today())).model_dump(mode="json")
        return JSONResponse(data, status_code=201)

    def api_update(
        athlete_id: str,
        record_id: str,
        body: schema_in,  # type: ignore[valid-type]
        db: DbSession,
        ctx: ClubCtx,
    ) -> Response:
        svc = factory(db, ctx)
        a = svc.athlete(athlete_id)
        obj = svc.get(record_id, a)
        raw = {**svc.snapshot(obj), **body.model_dump(exclude_unset=True)}
        saved = svc.update(obj, raw)
        db.commit()
        if saved.proposed:
            return _proposal(saved, a.id, sorted(saved.change.payload))  # type: ignore[union-attr]
        data = schema_out.model_validate(out(saved.record, ctx.today())).model_dump(mode="json")
        return JSONResponse(data)

    def api_delete(
        athlete_id: str, record_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx
    ) -> Response:
        svc = factory(db, ctx)
        a = svc.athlete(athlete_id)
        svc.delete(svc.get(record_id, a))
        db.commit()
        return Response(status_code=204)

    api_base = f"/athletes/{{athlete_id}}/{path}"
    api.add_api_route(
        api_base,
        api_list,
        methods=["GET"],
        response_model=list[schema_out],
        tags=[tag],  # type: ignore[valid-type]
    )
    api.add_api_route(
        api_base,
        api_create,
        methods=["POST"],
        status_code=201,
        response_model=schema_out,
        responses={202: {"model": ProposalOut}},
        tags=[tag],
    )
    api.add_api_route(
        f"{api_base}/{{record_id}}",
        api_update,
        methods=["PATCH"],
        response_model=schema_out,
        responses={202: {"model": ProposalOut}},
        tags=[tag],
    )
    api.add_api_route(
        f"{api_base}/{{record_id}}", api_delete, methods=["DELETE"], status_code=204, tags=[tag]
    )
