"""Admin "Club options" tab and JSON API: the settings of the whole club (see
``app.core.options``)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core import styles, timezones
from app.core.auth.confirm import check_confirmed, ensure_confirmed
from app.core.auth.deps import AdminActor, Auth, DbSession, SettingsDep
from app.core.context import Actor
from app.core.i18n import Translator, get_translator
from app.core.options import (
    OTHER_CHOICE,
    STAFF_SECOND_STEP,
    TIMEZONE,
    ClubOptions,
    OptionInvalid,
    OptionKind,
    OptionState,
    UnknownOption,
)
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

# Mounted under the admin routers: /admin/options and /api/v1/admin/options.
web = APIRouter(prefix="/options", include_in_schema=False)
api = APIRouter(prefix="/options", tags=["admin"])

PAGE = "/admin/options"
# The longest zone name of the tz database is 32 characters.
CITY_MAX = 64


def _service(db: DbSession, actor: AdminActor) -> ClubOptions:
    assert actor.club_id is not None
    return ClubOptions(db, actor.club_id)


def _actor(page: Page) -> Actor | None:
    return getattr(page.request.state, "actor", None)


def _zone_label(name: str, t: Translator) -> str:
    """«Київ (UTC+2)» for a nearby zone, «New York (UTC-5)» for another; the offset is
    today's, so it follows summer time."""
    key = timezones.city_key(name)
    if name == timezones.UTC_NAME:
        return t.gettext(key)
    city = t.gettext(key) if t.has(key) else timezones.place(name)
    return t.gettext("admin.options.timezone.choice", city=city, offset=timezones.offset(name))


def _area_cities(area: str, t: Translator) -> list[dict[str, str]]:
    """The zones of a part of the world as choices, by their label."""
    cities = [{"value": n, "label": _zone_label(n, t)} for n in timezones.area_zones(area)]
    return sorted(cities, key=lambda c: c["label"].casefold())


def _zone_controls(
    state: OptionState, t: Translator, shown: object
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The short list of zones (with the stored zone first when it is not in it, and
    «Інший…» last) and the two lists behind «Інший…»."""
    short = [{"value": c.value, "label": _zone_label(c.value, t)} for c in state.choices]
    if all(c["value"] != state.value for c in short):
        short.insert(0, {"value": str(state.value), "label": _zone_label(str(state.value), t)})
    short.append({"value": OTHER_CHOICE, "label": t.gettext("admin.options.timezone.other")})
    areas = [{"value": a, "label": t.gettext(f"timezone.area.{a}")} for a in timezones.AREA_KEYS]
    cities = [{"label": a["label"], "choices": _area_cities(a["value"], t)} for a in areas]
    zone = {"other": shown == OTHER_CHOICE, "areas": areas, "cities": cities}
    return [{"label": "", "choices": short}], zone


def describe(
    state: OptionState,
    t: Translator,
    *,
    error: OptionInvalid | None = None,
    raw: str | None = None,
    focus: bool = False,
    note: str = "",
) -> dict[str, Any]:
    """An option in the words of the interface: what the page shows and the API returns.
    After a refused value, ``error`` is the reason and ``shown`` what was typed.
    ``focus``: the option was just saved or reset, its control takes the focus."""
    option = state.option
    shown = state.value if raw is None else raw
    choice_groups: list[dict[str, Any]] = []
    zone: dict[str, Any] | None = None
    if option.key == TIMEZONE:
        choice_groups, zone = _zone_controls(state, t, shown)
    for c in state.choices if zone is None else ():
        heading = t.gettext(c.group_key) if c.group_key else ""
        if not choice_groups or choice_groups[-1]["label"] != heading:
            choice_groups.append({"label": heading, "choices": []})
        label = t.gettext(c.label_key) if c.label_key else c.value
        choice_groups[-1]["choices"].append({"value": c.value, "label": label})
    return {
        "key": option.key,
        "dom_id": _dom_id(option.key),
        "kind": option.kind.value,
        "label": t.gettext(option.label_key),
        "hint": t.gettext(option.hint_key),
        "group": t.gettext(option.group),
        "affects": list(option.affects),
        "value": state.value,
        "default": state.default,
        "is_default": not state.chosen,
        "choice_groups": choice_groups,
        "zone": zone,
        "min": option.min if option.kind is OptionKind.INT else None,
        "max": option.max if option.kind is OptionKind.INT else None,
        "max_length": option.max_length if option.kind is OptionKind.TEXT else None,
        "error": t.gettext(error.key, **error.params) if error is not None else "",
        "shown": shown,
        "focus": focus,
        # What the present value is about to do (``ClubOption.note``).
        "note": note,
        # The first option of the page carries the hint «i» about «типово» and «Скинути»,
        # by whichever of the two it shows (set by _hint_row, also for a redrawn row).
        "default_hint": False,
        # The interface style is chosen on radio cards with a picture of each style.
        "style_entries": styles.chooser(t.gettext) if option.key == styles.OPTION else [],
    }


def _grouped(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows under their headings, each heading where its first option stands."""
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["group"], []).append(row)
    return [{"label": label, "rows": members} for label, members in out.items()]


def _note(svc: ClubOptions, state: OptionState, t: Translator) -> str:
    say = state.option.note
    return say(svc.session, svc.club_id, t) if say is not None else ""


def _hint_row(svc: ClubOptions, row: dict[str, Any]) -> dict[str, Any]:
    """Mark ``row`` when it is the first option of the page. A fixed row, so that a
    row redrawn alone after a save or a reset shows the hint just as the page did."""
    states = svc.states()
    row["default_hint"] = bool(states) and states[0].option.key == row["key"]
    return row


def _dom_id(key: str) -> str:
    return "option-" + key.replace(".", "-")


def _render_page(
    page: Page,
    svc: ClubOptions,
    *,
    focus: str = "",
    error: OptionInvalid | None = None,
    raw: str | None = None,
) -> Response:
    """The whole page. ``focus`` is the key of the option that was just saved, reset
    or, with ``error``, refused: its control takes the focus."""
    rows = [
        describe(s, page.t, error=error, raw=raw, focus=True, note=_note(svc, s, page.t))
        if s.option.key == focus
        else describe(s, page.t, note=_note(svc, s, page.t))
        for s in svc.states(_actor(page))
    ]
    groups = _grouped(rows)
    if rows:
        rows[0]["default_hint"] = True
    return page.render(
        "core/admin/options.html",
        status_code=422 if error is not None else 200,
        option_groups=groups,
        tab="options",
    )


def _answer(
    page: Page,
    svc: ClubOptions,
    key: str,
    *,
    error: OptionInvalid | None = None,
    raw: str | None = None,
) -> Response:
    """After a save or a reset. With scripts: the option alone, to replace its row.
    Without: back to the page (a refused value: the page itself, with the reason). In
    both the option's control has the focus again."""
    if key == styles.OPTION and error is None:
        # A new style shows only on a whole page: load it again, the option focused (no
        # #fragment: a browser skips autofocus when the URL points at another element).
        return redirect(
            f"{PAGE}?focus={key}",
            flash=("success", "style.club_saved"),
            htmx=page.is_htmx,
        )
    if page.is_htmx:
        state = svc.state(key, _actor(page))
        note = _note(svc, state, page.t)
        row = _hint_row(svc, describe(state, page.t, error=error, raw=raw, focus=True, note=note))
        status_code = 422 if error is not None else 200
        response = page.render("core/admin/_option.html", status_code=status_code, opt=row)
        return response if error is not None else page.toast(response, "common.saved")
    if error is not None:
        return _render_page(page, svc, focus=key, error=error, raw=raw)
    return redirect(f"{PAGE}?focus={key}#{_dom_id(key)}", flash=("success", "common.saved"))


# ---- web ------------------------------------------------------------------------------


@web.get("")
def options_page(page: PageDep, db: DbSession, actor: AdminActor, focus: str = "") -> Response:
    return _render_page(page, _service(db, actor), focus=focus)


@web.get("/zones")
def options_zones(page: PageDep, actor: AdminActor, area: str = "") -> Response:
    """The cities of a part of the world, as the options of the «Місто» list. No part
    chosen («—» again): the placeholder alone, so that the list is emptied."""
    if area and area not in timezones.AREA_KEYS:
        raise HTTPException(404)
    cities = _area_cities(area, page.t) if area else []
    return page.render("core/admin/_zone_cities.html", cities=cities)


async def _confirm_option(
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    key: Annotated[str, Form(max_length=64)],
) -> None:
    """How the staff signs in is changed only by somebody who confirmed who they are."""
    if key == STAFF_SECOND_STEP:
        await check_confirmed(request, db, settings, auth)


@web.post("", dependencies=[Depends(_confirm_option)])
def options_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    key: Annotated[str, Form(max_length=64)],
    # An unticked box sends nothing: an empty value is "off" for a switch.
    value: Annotated[str, Form(max_length=4000)] = "",
    # The time zone: the city chosen behind «Інший…» (``value`` is then OTHER_CHOICE).
    # Longer than a zone name can be: refused in the row («Оберіть місто»), not as a 400.
    value_city: Annotated[str, Form(max_length=4000)] = "",
) -> Response:
    svc = _service(db, actor)
    try:
        if key == TIMEZONE and value == OTHER_CHOICE:
            city = value_city.strip()
            if not city or len(city) > CITY_MAX:
                svc.state(key, actor)  # an unknown or switched-off option is still a 404
                raise OptionInvalid("admin.options.error.city")
            svc.set(key, city, actor)
        else:
            svc.set(key, value, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
    except OptionInvalid as e:
        db.rollback()
        return _answer(page, svc, key, error=e, raw=value)
    db.commit()
    return _answer(page, svc, key)


@web.post("/reset", dependencies=[Depends(_confirm_option)])
def options_reset(
    page: PageDep, db: DbSession, actor: AdminActor, key: Annotated[str, Form(max_length=64)]
) -> Response:
    svc = _service(db, actor)
    try:
        svc.reset(key, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
    except OptionInvalid as e:
        db.rollback()
        return _answer(page, svc, key, error=e)
    db.commit()
    return _answer(page, svc, key)


# ---- API ------------------------------------------------------------------------------


class ChoiceOut(BaseModel):
    value: str
    label: str
    # The heading the choice stands under in a list, when the list has headings.
    group: str | None = None


class OptionOut(BaseModel):
    key: str
    kind: str  # bool | int | choice | text
    value: bool | int | str
    default: bool | int | str
    # True: the club did not choose, the default applies.
    is_default: bool
    label: str
    hint: str
    group: str
    # Whom the option touches: keys of ``settings_nav.AUDIENCES`` ("all", "admins", ...).
    affects: list[str]
    choices: list[ChoiceOut]
    min: int | None = None
    max: int | None = None
    max_length: int | None = None
    # What the present value is about to do, in words («… програма прибере …»), or empty.
    note: str = ""


class OptionIn(BaseModel):
    key: str = Field(max_length=64)
    # Required: a boolean, a whole number or a string, as the option's kind asks. No
    # value (or null) is refused; back to the default is the DELETE.
    value: Any


def _out(svc: ClubOptions, state: OptionState, t: Translator) -> OptionOut:
    row = describe(state, t, note=_note(svc, state, t))
    groups = row.pop("choice_groups")
    if state.option.key == TIMEZONE:
        # Every zone that can be set, the short list first; «Інший…» is the page's own.
        names = [c.value for c in (*state.choices, *state.option.more_choice_list())]
        choices = [ChoiceOut(value=n, label=_zone_label(n, t)) for n in names]
    else:
        choices = [
            ChoiceOut(value=c["value"], label=c["label"], group=g["label"] or None)
            for g in groups
            for c in g["choices"]
        ]
    return OptionOut(choices=choices, **{k: row[k] for k in OptionOut.model_fields if k in row})


@api.get("", response_model=list[OptionOut])
def api_options(db: DbSession, settings: SettingsDep, actor: AdminActor) -> list[OptionOut]:
    """The options of the club with their values (administrators only). Options of a
    module that is switched off for the club are left out."""
    t = get_translator(settings.default_locale)
    svc = _service(db, actor)
    return [_out(svc, s, t) for s in svc.states(actor)]


@api.put("", response_model=OptionOut)
def api_option_set(
    body: OptionIn, db: DbSession, settings: SettingsDep, actor: AdminActor, auth: Auth
) -> OptionOut:
    """Set one option. 404: no such option, or its module is off for the club; 422: the
    value is refused (``errors.value`` has the reason's key, ``message`` its text) or
    is missing: ``value`` is required and ``null`` is not a value. For the time zone a
    choice equal to the installation's zone is kept: it pins the zone of the club."""
    if body.key == STAFF_SECOND_STEP:
        ensure_confirmed(auth)
    svc = _service(db, actor)
    t = get_translator(settings.default_locale)
    try:
        svc.set(body.key, body.value, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
    except OptionInvalid as e:
        db.rollback()
        detail = {"errors": e.errors, "message": t.gettext(e.key, **e.params)}
        raise HTTPException(422, detail=detail) from e
    db.commit()
    return _out(svc, svc.state(body.key, actor), t)


@api.delete("/{key}", status_code=204)
def api_option_reset(
    key: str, db: DbSession, settings: SettingsDep, actor: AdminActor, auth: Auth
) -> Response:
    """Back to the default. 422: another option of the club does not allow it."""
    if key == STAFF_SECOND_STEP:
        ensure_confirmed(auth)
    try:
        _service(db, actor).reset(key, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
    except OptionInvalid as e:
        db.rollback()
        message = get_translator(settings.default_locale).gettext(e.key, **e.params)
        raise HTTPException(422, detail={"errors": e.errors, "message": message}) from e
    db.commit()
    return Response(status_code=204)
