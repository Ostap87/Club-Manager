"""The window an athlete's name opens in a list of another page: whom to call and the way
to the card (``static/js/athlete-quick.js``, ``athletes/_quick_shell.html``)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.contact_ways import WayLink
from app.core.i18n import Translator
from app.core.phones import compact_phone
from app.core.storage import StorageDep
from app.core.ui import blocked_path
from app.core.watch import count_card
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.bulk import selection_links
from app.modules.athletes.coach_contacts import staff_chat
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import CORE
from app.modules.athletes.views import AthleteView, _service

web = APIRouter(include_in_schema=False)


@dataclass(frozen=True)
class Call:
    kind: str  # athlete | parent | emergency
    who: str  # whose number it is
    phone: str  # as stored
    shown: str
    ways: Sequence[WayLink] = ()  # how they like to be reached, in their order


def calls(v: AthleteView, t: Translator) -> list[Call]:
    """The numbers to call, each once: of a minor the parents' first. Empty without the
    right to see contacts (``AthleteView`` gives none then)."""
    a: Athlete = v.a
    own = [Call("athlete", t.gettext("athletes.quick.own"), a.phone or "", v.phone, v.ways)]
    parents = [
        Call(
            "parent",
            _who(
                t.gettext(f"athletes.parents.relation.{p.relation}")
                if p.relation and p.relation != "other"
                else t.gettext("athletes.quick.parent"),
                p.name,
            ),
            p.phone or "",
            v.parent_phones.get(p.id, ""),
            v.parent_ways[p.id],
        )
        for p in v.parents
    ]
    emergency = Call(
        "emergency",
        _who(a.emergency_relationship or t.gettext("athletes.section.emergency"), a.emergency_name),
        a.emergency_phone or "",
        v.emergency_phone,
    )
    ordered = [*parents, emergency, *own] if v.minor else [*own, *parents, emergency]
    found: dict[str, Call] = {}
    for call in ordered:
        if call.shown:
            found.setdefault(compact_phone(call.phone), call)
    return list(found.values())


def _who(role: str, name: str | None) -> str:
    return f"{role}: {name}" if name else role


@web.get("/athletes/{athlete_id}/quick")
def athlete_quick(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{CORE}.read")
    a = _service(db, ctx, perms, storage, settings.max_upload_mb).repo.get(athlete_id)
    if not page.is_htmx:  # opened as an address of its own
        return redirect(f"/athletes/{athlete_id}")
    v = AthleteView(a, ctx.today(), perms, chat=staff_chat(db, ctx, perms, a))
    response = page.render(
        "athletes/_quick.html",
        a=a,
        v=v,
        calls=calls(v, page.t),
        links=[
            link
            for link in selection_links(db, ctx, perms)
            if link.one and not blocked_path(db, ctx.actor, link.one)
        ],
    )
    response.headers["Cache-Control"] = "no-store"  # personal data
    if v.can_contacts:
        count_card(db, athlete_id)
    return response
