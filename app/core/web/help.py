"""The user manual inside the application: table of contents with a search, a chapter, and
everything on one page for printing or saving as PDF. The same through the JSON API."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from pathlib import Path
from typing import Annotated, Any

from fastapi import HTTPException, Query
from fastapi.responses import Response
from PIL import Image

from app.core.auth.deps import ActorDep, DbSession, Perms
from app.core.help.chapters import (
    DEFAULT_LANG,
    SECTIONS,
    Chapter,
    search,
    snippet,
    visible_chapters,
)
from app.core.help.markdown import Heading, Picture, render
from app.core.i18n import Translator
from app.core.models import Role
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import STATIC_DIR, PageDep, static_url

log = logging.getLogger("scm.help")

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/help", tags=["help"])

IMAGE_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.(?:webp|png)$")
# A link to another chapter, as the renderer writes it.
CHAPTER_LINK = re.compile(r'<a href="/help/([a-z0-9-]+)(?:#[^"]*)?">(.*?)</a>', re.DOTALL)


@dataclass
class Shown:
    """A chapter ready for a page."""

    chapter: Chapter
    html: str
    headings: list[Heading]


@lru_cache(maxsize=512)
def _size(path: Path, _mtime: float) -> tuple[int, int]:
    try:
        with Image.open(path) as image:
            return image.size
    except OSError:
        return (0, 0)


def picture(lang: str, name: str) -> Picture | None:
    """A picture of the manual by its file name, or None when there is no such file."""
    if not IMAGE_NAME.match(name):
        return None
    # A chapter taken from the default language brings its pictures along.
    for folder in dict.fromkeys((lang, DEFAULT_LANG)):
        relative = f"manual/{folder}/{name}"
        path = STATIC_DIR / relative
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        width, height = _size(path, mtime)
        return Picture(static_url(relative), width, height)
    return None


def _only_readable(html: str, readable: set[str]) -> str:
    """Links to chapters the reader does not have (a module switched off, another role)
    become plain text: they would lead to a page that is not there."""

    def link(m: re.Match[str]) -> str:
        return m.group(0) if m.group(1) in readable else m.group(2)

    return CHAPTER_LINK.sub(link, html)


def show(
    chapter: Chapter,
    t: Translator,
    readable: list[Chapter],
    *,
    anchors: str = "s",
    lazy: bool = True,
) -> Shown:
    """``readable``: the chapters this reader has; links to others are not links."""
    try:
        done = render(
            chapter.body,
            picture=lambda name: picture(t.lang, name),
            note_label=lambda kind: t.gettext(f"manual.note.{kind}"),
            anchor_prefix=anchors,
            lazy=lazy,
        )
    except Exception:  # one chapter that cannot be shown must not take the others away
        log.exception("Manual chapter %s cannot be shown", chapter.slug)
        return Shown(chapter, f"<p>{escape(chapter.body)}</p>", [])
    html = _only_readable(done.html, {c.slug for c in readable})
    return Shown(chapter, html, [h for h in done.headings if h.level == 2])


def by_section(chapters: list[Chapter]) -> list[tuple[str, list[Chapter]]]:
    grouped = [(key, [c for c in chapters if c.section == key]) for key in SECTIONS]
    return [(key, found) for key, found in grouped if found]


@web.get("/help")
def manual_index(
    page: PageDep,
    db: DbSession,
    actor: ActorDep,
    perms: Perms,
    q: Annotated[str, Query(max_length=100)] = "",
) -> Response:
    chapters = visible_chapters(db, actor, perms, page.t.lang)
    query = " ".join(q.split())
    hits = [(c, snippet(c, query)) for c in search(chapters, query)] if query else []
    return page.render(
        "core/help/index.html",
        sections=by_section(chapters),
        query=query,
        hits=hits,
    )


@web.get("/help/print")
def manual_print(page: PageDep, db: DbSession, actor: ActorDep, perms: Perms) -> Response:
    chapters = visible_chapters(db, actor, perms, page.t.lang)
    shown = {c.slug: show(c, page.t, chapters, anchors=f"{c.slug}-", lazy=False) for c in chapters}
    return page.render(
        "core/help/print.html",
        sections=[(key, [shown[c.slug] for c in found]) for key, found in by_section(chapters)],
    )


@web.get("/help/{slug}")
def manual_chapter(
    slug: str, page: PageDep, db: DbSession, actor: ActorDep, perms: Perms
) -> Response:
    chapters = visible_chapters(db, actor, perms, page.t.lang)
    index = next((i for i, c in enumerate(chapters) if c.slug == slug), None)
    if index is None:
        raise NotFound
    chapter = chapters[index]
    # "Open the page" only when the chapter is about the reader's own pages: the staff
    # read the chapters of the personal cabinet, but have no cabinet to open.
    own = chapter.audience != "cabinet" or actor.role == Role.ATHLETE
    return page.render(
        "core/help/chapter.html",
        shown=show(chapter, page.t, chapters),
        sections=by_section(chapters),
        previous=chapters[index - 1] if index else None,
        following=chapters[index + 1] if index + 1 < len(chapters) else None,
        open_href=chapter.paths[0] if chapter.paths and own else None,
    )


def _brief(c: Chapter) -> dict[str, Any]:
    return {
        "slug": c.slug,
        "title": c.title,
        "summary": c.summary,
        "section": c.section,
        "audience": c.audience,
        "module": c.module,
    }


@api.get("")
def api_chapters(
    page: PageDep,
    db: DbSession,
    actor: ActorDep,
    perms: Perms,
    q: Annotated[str, Query(max_length=100)] = "",
) -> list[dict[str, Any]]:
    """The chapters the caller may read; with ``q``, those that contain every word."""
    chapters = visible_chapters(db, actor, perms, page.t.lang)
    query = " ".join(q.split())
    return [_brief(c) for c in (search(chapters, query) if query else chapters)]


@api.get("/{slug}")
def api_chapter(
    slug: str, page: PageDep, db: DbSession, actor: ActorDep, perms: Perms
) -> dict[str, Any]:
    chapters = visible_chapters(db, actor, perms, page.t.lang)
    chapter = next((c for c in chapters if c.slug == slug), None)
    if chapter is None:
        raise HTTPException(status_code=404)
    return {
        **_brief(chapter),
        "markdown": chapter.body,
        "html": show(chapter, page.t, chapters).html,
    }
