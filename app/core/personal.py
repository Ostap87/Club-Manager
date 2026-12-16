"""Personal settings that follow the account to every device: the theme.

Stage 2, task A fills this module. The final behaviour: a user chooses the light theme,
the dark one or "auto" (as on the device) in the user menu and on the page of personal
settings; ``POST /account/settings`` keeps the choice with the account through
``set_theme``. ``theme`` gives it to every page as ``<html data-theme="...">`` (the
template context has it as ``theme_pref``), where ``static/js/theme-init.js`` reads it
before the first paint: the saved choice, mirrored into the browser's storage, then what
the browser's storage holds, then "auto". An empty answer means that the user has not
chosen yet, so that what this device remembers still applies.

Until task A: nobody has a saved choice and nothing is kept; the theme is the device's
own, as before.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import Actor

THEMES: tuple[str, ...] = ("light", "dark", "auto")
DEFAULT_THEME = "auto"


def theme(db: Session, actor: Actor) -> str:
    """The theme this user saved, one of ``THEMES``; empty when the user has not chosen
    (the device's own choice applies, then ``DEFAULT_THEME``)."""
    return ""


def set_theme(db: Session, actor: Actor, value: str) -> None:
    """Remember the user's theme (the caller commits). A value outside ``THEMES`` is
    refused with ``ValueError``. Task A: nothing is kept yet."""
    if value not in THEMES:
        raise ValueError(f"Unknown theme: {value!r}")
