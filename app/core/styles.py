"""Interface styles: which look (colours, font, button shapes) a page is drawn in.

The club chooses its style with the club option ``OPTION`` (``app.core.options``); a member
of the staff may choose a style of their own, kept with the account as the user
preference ``PREF`` (``app.core.prefs``). Athletes and parents always see the club's
style. ``for_request`` gives the key to every page (the template context has it as
``ui_style``), and ``core/base.html`` writes it as ``<html data-style="...">``, so the
first paint is already in the right style. A light or dark theme is a separate choice
(``app.core.personal``) and works in every style.

A style is offered only when its CSS block exists: ``OFFERED`` lists those. A value that
is not offered (an old choice, a style removed later, a row edited by hand) never breaks
a page: the club's style, then ``DEFAULT`` applies. The design is
``docs/development/design/ui-styles-spec.md``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import NamedTuple

from sqlalchemy.orm import Session

from app.core import branding
from app.core.context import Actor
from app.core.models import Role
from app.core.options import ClubOptions, OptionChoice
from app.core.prefs import get_pref, set_pref

OPTION = "core.ui_style"
PREF = "ui.style"
DEFAULT = "classic"
# Every style the program knows, in the order of the choosers.
STYLES: tuple[str, ...] = ("classic", "minimal", "business", "contrast")
# The styles that have their CSS (static/src/app.css for classic, static/src/styles.css for
# the others) and may be chosen. A style is added to STYLES and here when its block lands.
OFFERED: tuple[str, ...] = STYLES
# What the personal chooser sends for "as the club" (the preference is removed).
AS_CLUB = "club"


class ThemeColors(NamedTuple):
    """The colour of the browser's bar (``<meta name="theme-color">``), light and dark:
    the page background of the style (``--color-page``), but the top bar
    (``--color-chrome``) for contrast. tests/unit/test_styles.py checks it against the
    CSS."""

    light: str
    dark: str


THEME_COLORS: dict[str, ThemeColors] = {
    "classic": ThemeColors("#f5f5f7", "#0c0c12"),
    "minimal": ThemeColors("#F2F2F7", "#000000"),
    "business": ThemeColors("#F6F9FC", "#0A1929"),
    "contrast": ThemeColors("#2C3E50", "#0F1720"),
}


def offered() -> tuple[str, ...]:
    """The styles that can be chosen now, in the order of ``STYLES``."""
    return tuple(key for key in STYLES if key in OFFERED)


def is_offered(value: object) -> bool:
    return isinstance(value, str) and value in offered()


def choices() -> Sequence[OptionChoice]:
    """The choices of the club option."""
    return tuple(OptionChoice(key, label_key=f"style.name.{key}") for key in offered())


def resolve(club: object, personal: object = None, *, staff: bool = False) -> str:
    """The style of a page: the personal choice of a member of the staff, then the
    club's, then ``DEFAULT``. A value that is not offered is passed over, never raised."""
    if staff and is_offered(personal):
        return personal  # type: ignore[return-value]
    if is_offered(club):
        return club  # type: ignore[return-value]
    return DEFAULT


def club_style(db: Session, club_id: str | None) -> str:
    """The style the club chose (cached with the other club options)."""
    if club_id is None:
        return DEFAULT
    return resolve(ClubOptions(db, club_id).get(OPTION))


def personal_style(db: Session, actor: Actor) -> str | None:
    """The style this member of the staff chose; None: as the club (also for an athlete,
    who has no choice)."""
    if actor.role == Role.ATHLETE or not actor.user_id or actor.club_id is None:
        return None
    value = get_pref(db, actor.user_id, actor.club_id, PREF)
    return value if is_offered(value) else None


def set_personal(db: Session, actor: Actor, value: str | None) -> None:
    """Remember the user's own style, or forget it with None (the caller commits).
    ``ValueError`` for a style that is not offered, ``PermissionError`` for an athlete."""
    if actor.role == Role.ATHLETE:
        raise PermissionError("An athlete has no style of their own")
    if value is not None and not is_offered(value):
        raise ValueError(f"Unknown style: {value!r}")
    if not actor.user_id or actor.club_id is None:
        return
    set_pref(db, actor.user_id, actor.club_id, PREF, value)


def for_request(db: Session, actor: Actor | None, club_id: str | None, path: str) -> str:
    """The style of one page. Signed in: the user's own (staff) or the club's. Signed out
    (sign-in, password reset, invitation): the style of the installation's only club,
    else ``DEFAULT``. The setup wizard (``/setup``) is always ``DEFAULT``."""
    if path == "/setup" or len(offered()) <= 1:
        return DEFAULT  # with one style offered there is nothing to read
    if actor is None or club_id is None:
        club = branding.only_club(db)
        return club_style(db, club.id if club is not None else None)
    personal = personal_style(db, actor)
    if personal is not None:
        return personal
    return club_style(db, club_id)


def theme_colors(style: str) -> ThemeColors:
    return THEME_COLORS.get(style, THEME_COLORS[DEFAULT])


def for_club(db: Session, club_id: str | None) -> dict[str, object]:
    """The style of a signed-out page that knows its club (an invitation): render keywords
    that take the place of what ``for_request`` found without it (none while only one
    style is offered: nothing to read)."""
    if len(offered()) <= 1:
        return {}
    style = club_style(db, club_id)
    return {"ui_style": style, "theme_colors": theme_colors(style)}


def chooser(gettext: Callable[..., str], *, club: str | None = None) -> list[dict[str, str]]:
    """The entries of a chooser (``core/partials/_style_choice.html``): the offered
    styles; with ``club`` (the personal chooser) first "as the club", which shows the
    club's style."""
    entries = []
    if club is not None:
        entries.append(
            {
                "value": AS_CLUB,
                "label": gettext("style.as_club", style=gettext(f"style.name.{club}")),
                "about": gettext("style.as_club_about"),
                "swatch": club,
            }
        )
    for key in offered():
        entries.append(
            {
                "value": key,
                "label": gettext(f"style.name.{key}"),
                "about": gettext(f"style.about.{key}"),
                "swatch": key,
            }
        )
    return entries
