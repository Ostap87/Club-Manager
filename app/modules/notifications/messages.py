"""Message texts, rendered from Jinja templates (``templates/notifications/messages``)
with the i18n catalog. The first non-empty line of a rendered template is the title,
the rest is the body. Texts are plain; each channel escapes them for its format."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from app.core.i18n import Translator, get_translator

TEMPLATES = Path(__file__).resolve().parent / "templates" / "notifications" / "messages"


@dataclass(frozen=True)
class Rendered:
    title: str
    body: str


_env: Environment | None = None


def _environment() -> Environment:
    global _env
    if _env is None:
        _env = Environment(
            loader=FileSystemLoader(str(TEMPLATES)),
            # Plain text (never HTML): each channel escapes for its own format.
            autoescape=select_autoescape(enabled_extensions=(), default=False),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=False,
        )
        _env.filters["d"] = lambda v: v.strftime("%d.%m.%Y") if v else ""
    return _env


def _when(t: Translator, days: int) -> str:
    """The words for a number of days; a reminder that waited may come after the day."""
    if days == 0:
        return t.gettext("notifications.msg.today")
    key = "notifications.msg.in_days" if days > 0 else "notifications.msg.days_ago"
    return t.ngettext(key, abs(days))


def render(kind: str, lang: str = "uk", **context: Any) -> Rendered:
    t = get_translator(lang)
    text = (
        _environment()
        .get_template(f"{kind}.txt")
        .render(_=t.gettext, ngettext=t.ngettext, when=partial(_when, t), **context)
    )
    lines = [line.rstrip() for line in text.strip().splitlines()]
    title = lines[0].strip() if lines else kind
    body = "\n".join(lines[1:]).strip()
    return Rendered(title=title[:200], body=body)
