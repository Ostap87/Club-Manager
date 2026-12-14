"""The user manual: chapters written in Markdown, shown inside the application.

Where chapters live:

- ``app/core/help/content/<lang>/*.md``: what belongs to no module (what the application
  is, first steps, access rights, settings);
- ``<module>/help/<lang>/*.md``: a module explains itself. Its chapters disappear together
  with the module when it is switched off for the club or the role.

A chapter starts with a few ``key: value`` lines between two ``---`` lines::

    ---
    title: Attendance
    summary: How to mark a training and look at the history.
    section: athletes
    order: 30
    audience: staff
    paths: /attendance
    ---

``section`` is one of ``SECTIONS``; ``audience`` says who reads it: ``all``, ``staff``
(coaches and administrators), ``admin``, or ``cabinet`` (athletes and parents; the staff
see these too, to help them). ``paths`` (optional, comma separated) are the pages the
chapter explains: the help button of such a page leads straight to it.

The file name gives the address: ``30-attendance.md`` is ``/help/attendance``. Pictures
are in ``static/manual/<lang>/`` and are named in the text by file name only.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.help.markdown import plain
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden

log = logging.getLogger("scm.help")

CONTENT_DIR = Path(__file__).resolve().parent / "content"
DEFAULT_LANG = "uk"
# Sections of the table of contents, in display order (labels: ``manual.section.<key>``).
SECTIONS = ("start", "athletes", "competitions", "comms", "club", "data", "admin", "cabinet")
AUDIENCES = ("all", "staff", "admin", "cabinet")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FILE = re.compile(r"^(?:\d+-)?(.+)\.md$")


@dataclass(frozen=True)
class Chapter:
    slug: str
    title: str
    summary: str
    section: str
    order: int
    audience: str
    module: str | None  # None: a chapter of core
    body: str  # Markdown without the header
    paths: tuple[str, ...] = ()
    text: str = field(default="", compare=False)  # lower-case plain text, for the search

    @property
    def href(self) -> str:
        return f"/help/{self.slug}"


class BadChapter(ValueError):
    pass


def parse(path: Path, module: str | None) -> Chapter:
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = _FILE.match(path.name)
    slug = m.group(1) if m else ""
    if not SLUG.match(slug):
        raise BadChapter(f"{path}: the file name must be [NN-]some-words.md")
    if not raw.startswith("---\n") or "\n---\n" not in raw[4:]:
        raise BadChapter(f"{path}: no header between --- lines")
    head, body = raw[4:].split("\n---\n", 1)
    meta: dict[str, str] = {}
    for line in head.split("\n"):
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise BadChapter(f"{path}: header line without a colon: {line!r}")
        meta[key.strip()] = value.strip()
    unknown = set(meta) - {"title", "summary", "section", "order", "audience", "paths"}
    if unknown:
        raise BadChapter(f"{path}: unknown header keys {sorted(unknown)}")
    title = meta.get("title", "")
    section = meta.get("section", "")
    audience = meta.get("audience", "staff")
    if not title:
        raise BadChapter(f"{path}: no title")
    if section not in SECTIONS:
        raise BadChapter(f"{path}: section must be one of {SECTIONS}")
    if audience not in AUDIENCES:
        raise BadChapter(f"{path}: audience must be one of {AUDIENCES}")
    try:
        order = int(meta.get("order", "100"))
    except ValueError as e:
        raise BadChapter(f"{path}: order must be a number") from e
    paths = tuple(p.strip() for p in meta.get("paths", "").split(",") if p.strip())
    if any(not p.startswith("/") for p in paths):
        raise BadChapter(f"{path}: paths must start with /")
    summary = meta.get("summary", "")
    text = " ".join([title, summary, plain(body)]).casefold()
    return Chapter(slug, title, summary, section, order, audience, module, body, paths, text)


def _dirs(lang: str) -> list[tuple[Path, str | None]]:
    out: list[tuple[Path, str | None]] = [(CONTENT_DIR / lang, None)]
    out += [(spec.package_dir / "help" / lang, spec.name) for spec in registry.all()]
    return [(d, name) for d, name in out if d.is_dir()]


# path -> (mtime, chapter): a changed file is read again, the others are not.
_cache: dict[Path, tuple[float, Chapter]] = {}


def all_chapters(lang: str = DEFAULT_LANG) -> list[Chapter]:
    """Every chapter of the language, in reading order. A file that cannot be read as a
    chapter is logged and left out, so that one bad file does not take the manual away
    (the tests refuse such files)."""
    found: list[Chapter] = []
    seen: dict[str, Path] = {}
    for directory, module in _dirs(lang):
        for path in sorted(directory.glob("*.md")):
            try:
                mtime = path.stat().st_mtime
                cached = _cache.get(path)
                if cached is None or cached[0] != mtime:
                    cached = (mtime, parse(path, module))
                    _cache[path] = cached
            except (OSError, BadChapter):
                log.exception("Manual chapter %s cannot be read", path)
                continue
            chapter = cached[1]
            if chapter.slug in seen:
                log.error("Manual chapter %s repeats the address of %s", path, seen[chapter.slug])
                continue
            seen[chapter.slug] = path
            found.append(chapter)
    order = {key: i for i, key in enumerate(SECTIONS)}
    return sorted(found, key=lambda c: (order[c.section], c.order, c.slug))


def audiences_of(actor: Actor) -> frozenset[str]:
    if actor.role == Role.ATHLETE:
        return frozenset({"all", "cabinet"})
    if actor.is_admin:
        return frozenset(AUDIENCES)
    return frozenset({"all", "staff", "cabinet"})


def visible_chapters(
    db: Session, actor: Actor, perms: PermissionService, lang: str = DEFAULT_LANG
) -> list[Chapter]:
    """The chapters this person may read: written for the role, and of modules the
    person can use. A module counts as usable when it is on for the club and the role,
    is not hidden from the person, and, if it has menu entries for the role, at least
    one of them is in the person's menu (a coach without access to memberships does not
    get the chapter about them)."""
    # Imported here: the page helpers import this module for the help button.
    from app.core.web.templating import visible_nav_items

    chapters = all_chapters(lang) or all_chapters(DEFAULT_LANG)
    audiences = audiences_of(actor)
    access = ModuleAccess(db, actor.club_id) if actor.club_id is not None else None
    role = actor.role.value if actor.role is not None else ""
    in_menu = {n.href for n in visible_nav_items(db, actor, perms)} if access else set()
    usable: dict[str, bool] = {}

    def module_on(name: str) -> bool:
        if name not in usable:
            spec = registry.get(name)
            on = bool(
                spec is not None
                and access is not None
                and access.is_enabled(name, actor.role)
                and not module_hidden(db, actor, name)
            )
            if on and spec is not None:
                entries = [n for n in spec.nav if not n.roles or role in n.roles]
                on = not entries or any(n.href in in_menu for n in entries)
            usable[name] = on
        return usable[name]

    return [
        c for c in chapters if c.audience in audiences and (c.module is None or module_on(c.module))
    ]


def chapter_for_path(chapters: list[Chapter], path: str) -> Chapter | None:
    """The chapter that explains the page: the longest declared prefix wins. "/" is the
    home page only, not a prefix of everything."""
    best: tuple[int, Chapter] | None = None
    for c in chapters:
        for p in c.paths:
            under = p != "/" and path.startswith(p.rstrip("/") + "/")
            if (path == p or under) and (best is None or len(p) > best[0]):
                best = (len(p), c)
    return best[1] if best else None


def page_help(actor: Actor, path: str, lang: str = DEFAULT_LANG) -> str:
    """Where the help button of a page leads: the chapter about the page, written for
    the person's role, or the table of contents."""
    audiences = audiences_of(actor)
    chapters = [c for c in all_chapters(lang) if c.audience in audiences]
    chapter = chapter_for_path(chapters, path)
    return chapter.href if chapter else "/help"


def search(chapters: list[Chapter], query: str) -> list[Chapter]:
    """Chapters that contain every word of the query; a match in the title first."""
    words = [w for w in query.casefold().split() if w]
    if not words:
        return []
    hits = [c for c in chapters if all(w in c.text for w in words)]
    return sorted(hits, key=lambda c: not all(w in c.title.casefold() for w in words))


def snippet(chapter: Chapter, query: str, width: int = 160) -> str:
    """A piece of the chapter around the first word found (plain text)."""
    text = " ".join(plain(chapter.body).split())
    low = text.casefold()
    at = min((i for w in query.casefold().split() if (i := low.find(w)) >= 0), default=-1)
    if at < 0:
        return chapter.summary
    start = max(0, at - width // 3)
    piece = text[start : start + width].strip()
    return ("…" if start else "") + piece + ("…" if start + width < len(text) else "")
