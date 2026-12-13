"""Quick athlete search from any page: a search box in the top bar that opens a dialog
(Ctrl+K), and ``GET /athletes/quick`` that fills it with the first matches.

The box is offered through the template global ``quick_search`` (core's layout calls it
when a module installed one), so core does not know about athletes.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import Response
from jinja2 import pass_context
from markupsafe import Markup
from sqlalchemy import func, select

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.web.templating import PageDep
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import search
from app.modules.athletes.service import CORE, AthleteRepository

web = APIRouter(include_in_schema=False)

LIMIT = 8
MIN_CHARS = 2
NAV_KEY = "nav:/athletes"


@web.get("/athletes/quick")
def quick_results(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    q: Annotated[str, Query(max_length=100)] = "",
) -> Response:
    """Up to ``LIMIT`` athletes the user may see whose name, nickname or phone matches."""
    perms.require(f"{CORE}.read")
    q = q.strip()
    rows: list[dict[str, Any]] = []
    total = 0
    if len(q) >= MIN_CHARS:
        repo = AthleteRepository(db, ctx)
        stmt = repo.query().where(search(q))
        total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        today = date.today()
        for a in repo.list(stmt.order_by(Athlete.sort_name).limit(LIMIT)):
            version = a.updated_at.strftime("%Y%m%d%H%M%S") if a.updated_at else ""
            club = a.member_club if a.member_club and a.member_club.deleted_at is None else None
            rows.append(
                {
                    "id": a.id,
                    "name": a.full_name,
                    "initials": a.initials,
                    "nickname": a.nickname,
                    "age": age_on(a.birth_date, today),
                    "status": a.status,
                    "club": club.label if club else "",
                    "thumb": f"/athletes/{a.id}/photo?size=thumb&v={version}"
                    if a.photo_thumb_key
                    else None,
                }
            )
    return page.render(
        "athletes/_quick_results.html", q=q, rows=rows, total=total, min_chars=MIN_CHARS
    )


@pass_context
def quick_search(context: Any, part: str) -> Markup:
    """The search box (``part="button"``) or its dialog (``part="dialog"``), for users
    who may read athletes and have the section in their menu."""
    perms = context.get("perms")
    if perms is None or not perms.can(f"{CORE}.read"):
        return Markup("")
    if NAV_KEY in context.get("ui_hidden", ()) or "athletes" not in context.get(
        "enabled_modules", ()
    ):
        return Markup("")
    name = "athletes/_quick_dialog.html" if part == "dialog" else "athletes/_quick_button.html"
    tpl = context.environment.get_template(name)
    return Markup(tpl.render(_=context["_"]))  # noqa: S704 - autoescaping environment


def install_template_globals() -> None:
    from app.core.web.templating import templates

    templates().env.globals["quick_search"] = quick_search
