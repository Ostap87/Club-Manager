"""Admin "Club options" tab and JSON API: the settings of the whole club (see
``app.core.options``)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core import styles
from app.core.auth.deps import AdminActor, DbSession, SettingsDep
from app.core.i18n import Translator, get_translator
from app.core.options import (
    ClubOptions,
    OptionInvalid,
    OptionKind,
    OptionState,
    UnknownOption,
)
from app.core.web.templating import Page, PageDep, redirect

# Mounted under the admin routers: /admin/options and /api/v1/admin/options.
web = APIRouter(prefix="/options", include_in_schema=False)
api = APIRouter(prefix="/options", tags=["admin"])

PAGE = "/admin/options"


def _service(db: DbSession, actor: AdminActor) -> ClubOptions:
    assert actor.club_id is not None
    return ClubOptions(db, actor.club_id)


def describe(
    state: OptionState,
    t: Translator,
    *,
    error: OptionInvalid | None = None,
    raw: str | None = None,
    focus: bool = False,
) -> dict[str, Any]:
    """An option in the words of the interface: what the page shows and the API returns.
    After a refused value, ``error`` is the reason and ``shown`` what was typed.
    ``focus``: the option was just saved or reset, its control takes the focus."""
    option = state.option
    choice_groups: list[dict[str, Any]] = []
    for c in state.choices:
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
        "value": state.value,
        "default": state.default,
        "is_default": not state.chosen,
        "choice_groups": choice_groups,
        "min": option.min if option.kind is OptionKind.INT else None,
        "max": option.max if option.kind is OptionKind.INT else None,
        "max_length": option.max_length if option.kind is OptionKind.TEXT else None,
        "error": t.gettext(error.key, **error.params) if error is not None else "",
        "shown": state.value if raw is None else raw,
        "focus": focus,
        # The interface style is chosen on radio cards with a picture of each style.
        "style_entries": styles.chooser(t.gettext) if option.key == styles.OPTION else [],
    }


def _grouped(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows under their headings, each heading where its first option stands."""
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["group"], []).append(row)
    return [{"label": label, "rows": members} for label, members in out.items()]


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
        describe(s, page.t, error=error, raw=raw, focus=True)
        if s.option.key == focus
        else describe(s, page.t)
        for s in svc.states()
    ]
    return page.render(
        "core/admin/options.html",
        status_code=422 if error is not None else 200,
        option_groups=_grouped(rows),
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
        row = describe(svc.state(key), page.t, error=error, raw=raw, focus=True)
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


@web.post("")
def options_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    key: Annotated[str, Form(max_length=64)],
    # An unticked box sends nothing: an empty value is "off" for a switch.
    value: Annotated[str, Form(max_length=4000)] = "",
) -> Response:
    svc = _service(db, actor)
    try:
        svc.set(key, value, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
    except OptionInvalid as e:
        db.rollback()
        return _answer(page, svc, key, error=e, raw=value)
    db.commit()
    return _answer(page, svc, key)


@web.post("/reset")
def options_reset(
    page: PageDep, db: DbSession, actor: AdminActor, key: Annotated[str, Form(max_length=64)]
) -> Response:
    svc = _service(db, actor)
    try:
        svc.reset(key, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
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
    choices: list[ChoiceOut]
    min: int | None = None
    max: int | None = None
    max_length: int | None = None


class OptionIn(BaseModel):
    key: str = Field(max_length=64)
    # Required: a boolean, a whole number or a string, as the option's kind asks. No
    # value (or null) is refused; back to the default is the DELETE.
    value: Any


def _out(state: OptionState, t: Translator) -> OptionOut:
    row = describe(state, t)
    choices = [
        ChoiceOut(value=c["value"], label=c["label"], group=g["label"] or None)
        for g in row.pop("choice_groups")
        for c in g["choices"]
    ]
    return OptionOut(choices=choices, **{k: row[k] for k in OptionOut.model_fields if k in row})


@api.get("", response_model=list[OptionOut])
def api_options(db: DbSession, settings: SettingsDep, actor: AdminActor) -> list[OptionOut]:
    """The options of the club with their values (administrators only). Options of a
    module that is switched off for the club are left out."""
    t = get_translator(settings.default_locale)
    return [_out(s, t) for s in _service(db, actor).states()]


@api.put("", response_model=OptionOut)
def api_option_set(
    body: OptionIn, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> OptionOut:
    """Set one option. 404: no such option, or its module is off for the club; 422: the
    value is refused (``errors.value`` has the reason's key, ``message`` its text) or
    is missing: ``value`` is required and ``null`` is not a value. For the time zone a
    choice equal to the installation's zone is kept: it pins the zone of the club."""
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
    return _out(svc.state(body.key), t)


@api.delete("/{key}", status_code=204)
def api_option_reset(key: str, db: DbSession, actor: AdminActor) -> Response:
    """Back to the default."""
    try:
        _service(db, actor).reset(key, actor)
    except UnknownOption as e:
        raise HTTPException(404) from e
    db.commit()
    return Response(status_code=204)
