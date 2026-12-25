"""The public form "sign up for a trial": ``/trial/<token>`` for people and
``/api/v1/trials/public/<token>`` for programs. Nobody signs in here.

These routes must not get the module guard of the staff routes (it needs a signed-in
user): they are contributed through the extension point ``core.public_router``
(``PUBLIC_ROUTER_EXTENSION_POINT``) and check the module of the link's club themselves
(``find_link``: a link of a club that switched the module off answers 404). CSRF is the
global check of core: before signing in it is bound to the pre-session cookie the form
page sets.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.auth.deps import DbSession, OptionalAuth, SettingsDep, client_ip, csrf_token_for
from app.core.errors import ValidationFailed
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.trials.models import TrialLink
from app.modules.trials.public import (
    COMMENT_MAX,
    HONEYPOT,
    MAX_BODY,
    PUBLIC_API_PATH,
    PUBLIC_PATH,
    SUBMIT_LOCK,
    PublicForm,
    RateLimited,
    find_link,
    groups_payload,
)
from app.modules.trials.schemas import (
    PublicAcceptedOut,
    PublicFormOut,
    PublicGroupOut,
    PublicRequestIn,
)
from app.modules.trials.service import EMAIL_MAX, NAME_MAX, PARENT_NAME_MAX

PUBLIC_ROUTER_EXTENSION_POINT = "core.public_router"

router = APIRouter()
api = APIRouter(tags=["trials"])

# The token is in the address: keep it out of Referer headers and caches.
PRIVATE = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
FIELDS = (
    "first_name",
    "last_name",
    "birth_date",
    "phone",
    "email",
    "parent_name",
    "parent_phone",
    "group_id",
    "preferred_date",
    "comment",
)


def _link(db: Session, token: str) -> TrialLink:
    try:
        return find_link(db, token)
    except NotFound as exc:
        raise HTTPException(status_code=404) from exc


def _check_size(request: Request) -> None:
    """The size limit of the whole request. It is read from ``Content-Length``, so a
    request without one (chunked) is refused too (411): browsers and HTTP clients send
    it for a form or a JSON body this small."""
    length = request.headers.get("content-length")
    if length is None:
        raise HTTPException(status_code=411)
    try:
        size = int(length)
    except ValueError as exc:
        raise HTTPException(status_code=400) from exc
    if size > MAX_BODY:
        raise HTTPException(status_code=413)


def _is_form(request: Request) -> bool:
    return request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded")


# ---- the page -----------------------------------------------------------------------------


def _page(
    page: Any,
    form: PublicForm,
    token: str,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    response: Response = page.render(
        "trials/public_form.html",
        status_code=status_code,
        token=token,
        info=form.info(),
        v=values or {},
        errors=errors or {},
        honeypot=HONEYPOT,
        limits={
            "name": NAME_MAX,
            "parent": PARENT_NAME_MAX,
            "email": EMAIL_MAX,
            "comment": COMMENT_MAX,
        },
    )
    response.headers.update(PRIVATE)
    return response


@router.get(PUBLIC_PATH + "{token}", include_in_schema=False)
def public_form(
    token: str, request: Request, page: PageDep, db: DbSession, settings: SettingsDep
) -> Response:
    link = _link(db, token)
    return _page(page, PublicForm(db, settings, link, client_ip(request)), token)


@router.post(PUBLIC_PATH + "{token}", include_in_schema=False)
async def public_send(
    token: str, request: Request, page: PageDep, db: DbSession, settings: SettingsDep
) -> Response:
    link = _link(db, token)
    _check_size(request)
    if not _is_form(request):
        raise HTTPException(status_code=415)  # no files, ever
    raw = await request.form()
    values = {k: str(raw.get(k) or "") for k in FIELDS}
    form = PublicForm(db, settings, link, client_ip(request))
    done = redirect(PUBLIC_PATH + token + "/done")
    done.headers.update(PRIVATE)
    if form.is_robot(raw):
        return done  # the same answer, nothing is kept
    # The lock and the database work run in the thread pool, like the API route's: waiting
    # for the lock must never block the event loop (and every other request with it).
    return await run_in_threadpool(_store, page, db, form, token, values, raw.get("consent"), done)


def _store(
    page: Any,
    db: Session,
    form: PublicForm,
    token: str,
    values: dict[str, str],
    consent: Any,
    done: Response,
) -> Response:
    with SUBMIT_LOCK:
        try:
            form.check_rate()
        except RateLimited:
            return _page(page, form, token, values, {"_": "trials.public.too_many"}, 429)
        try:
            cleaned = form.clean({**values, "consent": consent})
        except ValidationFailed as exc:
            return _page(page, form, token, values, exc.errors, 422)
        try:
            form.submit(cleaned)
        except ValidationFailed as exc:
            db.rollback()
            return _page(page, form, token, values, exc.errors, 422)
        db.commit()
    return done


@router.get(PUBLIC_PATH + "{token}/done", include_in_schema=False)
def public_done(token: str, page: PageDep, db: DbSession, settings: SettingsDep) -> Response:
    link = _link(db, token)
    info = PublicForm(db, settings, link).info()
    response: Response = page.render("trials/public_done.html", info=info, token=token)
    response.headers.update(PRIVATE)
    return response


# ---- the API ------------------------------------------------------------------------------


@api.get(PUBLIC_API_PATH + "{token}", response_model=PublicFormOut)
def api_public_form(
    token: str,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    auth: OptionalAuth,
) -> Any:
    """What the public form offers (no sign-in). Send ``csrf_token`` back as the
    ``X-CSRF-Token`` header, with the cookies of this answer."""
    link = _link(db, token)
    info = PublicForm(db, settings, link, client_ip(request)).info()
    body = PublicFormOut(
        club=info.club_name,
        member_club=info.member_club_name,
        groups=[PublicGroupOut.model_validate(g) for g in groups_payload(info.groups)],
        privacy_url=info.privacy_url,
        csrf_token=csrf_token_for(request, auth, settings),
    )
    return JSONResponse(body.model_dump(mode="json"), headers=PRIVATE)


@api.post(PUBLIC_API_PATH + "{token}", response_model=PublicAcceptedOut, status_code=202)
def api_public_send(
    token: str, body: PublicRequestIn, request: Request, db: DbSession, settings: SettingsDep
) -> Any:
    """Send a request for a trial (no sign-in; CSRF, the hidden field ``website``, the
    rate limit and the field limits of the web form apply). The answer is the same for a
    new person and for one the club already knows; 429 when too many requests came."""
    link = _link(db, token)
    _check_size(request)
    form = PublicForm(db, settings, link, client_ip(request))
    accepted = JSONResponse(PublicAcceptedOut().model_dump(), status_code=202, headers=PRIVATE)
    raw = body.model_dump()
    if form.is_robot(raw):
        return accepted
    with SUBMIT_LOCK:
        try:
            form.check_rate()
        except RateLimited as exc:
            raise HTTPException(status_code=429, detail="too_many_requests") from exc
        form.submit(form.clean(raw))
        db.commit()
    return accepted


router.include_router(api)
