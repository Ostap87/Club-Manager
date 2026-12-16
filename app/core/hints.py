"""Hints: the short "i" explanations next to an element, and the user's switch for them.

Stage 2, task D fills this module. The final behaviour: a template calls the macro
``hint(key, about="")`` of ``core/partials/_hint.html``; it draws a small round button that
shows one or two sentences on demand (a click, a tap, Enter or Space; never on hover). The
text lives in the locale file of whoever calls the macro, under ``<module>.hints.<element>``
(plain text, at most 200 characters). Every user can switch the hints off on the page of
personal settings: the choice is the user preference ``PREF`` (``app.core.prefs``), a row
only when hints are off, so they are on for a new user. While they are off the macro draws
nothing.

Until task D: hints are on for everybody, the choice is not kept, and the macro draws
nothing.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import Actor

PREF = "ui.hints"


def enabled(db: Session, actor: Actor) -> bool:
    """Whether this user sees hints (on unless the user switched them off); the template
    context has it as ``hints_on``."""
    return True


def set_enabled(db: Session, actor: Actor, on: bool) -> None:
    """Remember the user's choice (the caller commits). Task D: does nothing yet."""
