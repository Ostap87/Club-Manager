"""First-run setup page (``/setup``)."""

from __future__ import annotations

from typing import Annotated

from fastapi import Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError

from app.core.audit.service import bind_actor, record
from app.core.auth.deps import DbSession, SettingsDep, client_ip
from app.core.context import Actor
from app.core.setup import service
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(include_in_schema=False)


@web.get("/setup")
def setup_page(page: PageDep, db: DbSession, settings: SettingsDep) -> Response:
    if not service.needs_setup(db):
        raise HTTPException(status_code=404)
    service.ensure_code(settings)
    return page.render("core/setup/setup.html", form=service.SetupForm(), errors={})


@web.post("/setup")
def setup_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    code: Annotated[str, Form(max_length=64)] = "",
    club_name: Annotated[str, Form(max_length=300)] = "",
    display_name: Annotated[str, Form(max_length=300)] = "",
    username: Annotated[str, Form(max_length=128)] = "",
    email: Annotated[str, Form(max_length=300)] = "",
    password: Annotated[str, Form(max_length=1024)] = "",
    password2: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    if not service.needs_setup(db):
        raise HTTPException(status_code=404)
    form = service.SetupForm(
        code=code,
        club_name=club_name,
        display_name=display_name,
        username=username,
        email=email,
        password=password,
        password2=password2,
    )
    errors = service.validate(settings, form)
    if errors:
        form.password = form.password2 = ""
        return page.render("core/setup/setup.html", status_code=400, form=form, errors=errors)
    bind_actor(db, Actor(None, "setup", None, None, ip=client_ip(request)))
    try:
        club, user = service.create_club_and_manager(db, form)
        record(
            db,
            "setup",
            "club",
            club.id,
            club_id=club.id,
            summary=f"First-run setup: club {club.name!r}, manager {user.username!r}",
        )
        db.commit()
    except (service.SetupDone, IntegrityError) as e:
        # Another request finished the first run meanwhile: never a second owner.
        db.rollback()
        raise HTTPException(status_code=404) from e
    service.discard_code(settings)
    # After the first sign-in the wizard goes on: where the data is stored.
    return redirect("/login?next=/setup/storage", flash=("success", "setup.done"))
