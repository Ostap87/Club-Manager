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
chapter explains: the help button of such a page leads straight to it. ``*`` stands for one
part of the address: ``/athletes/*/family`` is the family page of any athlete.

The file name gives the address: ``30-attendance.md`` is ``/help/attendance``. Pictures
are in ``static/manual/<lang>/`` and are named in the text by file name only.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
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
# A chapter is a page or two of text: a file much larger than that is a mistake.
MAX_BYTES = 200_000
# How long the assembled list of chapters is used before the files are looked at again.
RECHECK_SECONDS = 5.0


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

    @property
    def page(self) -> str | None:
        """The first page it explains that has one address (not that of any athlete)."""
        return next((p for p in self.paths if "*" not in p), None)


class BadChapter(ValueError):
    pass


def parse(path: Path, module: str | None) -> Chapter:
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise BadChapter(f"{path}: larger than {MAX_BYTES} bytes")
    # "utf-8-sig": a file saved with a byte order mark is still a chapter. Another
    # encoding fails here with a ValueError, like every other fault of a chapter.
    raw = data.decode("utf-8-sig").replace("\r\n", "\n")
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
    if any(not p.startswith("/") or p.startswith("//") or "\\" in p for p in paths):
        raise BadChapter(f"{path}: paths must be pages of the application (/athletes)")
    summary = meta.get("summary", "")
    text = " ".join([title, summary, plain(body)]).casefold()
    return Chapter(slug, title, summary, section, order, audience, module, body, paths, text)


def _dirs(lang: str) -> list[tuple[Path, str | None]]:
    out: list[tuple[Path, str | None]] = [(CONTENT_DIR / lang, None)]
    out += [(spec.package_dir / "help" / lang, spec.name) for spec in registry.all()]
    return [(d, name) for d, name in out if d.is_dir()]


# path -> (mtime, chapter): a changed file is read again, the others are not. None: the
# file cannot be read as a chapter (said in the log once, until the file changes).
_cache: dict[Path, tuple[float, Chapter | None]] = {}
# language -> (when it was put together, the chapters).
_lists: dict[str, tuple[float, list[Chapter]]] = {}
_told: set[str] = set()


def _read(path: Path, module: str | None) -> Chapter | None:
    mtime = path.stat().st_mtime
    cached = _cache.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        chapter: Chapter | None = parse(path, module)
    except (OSError, ValueError):  # also a text that is not UTF-8
        log.exception("Manual chapter %s cannot be read", path)
        chapter = None
    _cache[path] = (mtime, chapter)
    return chapter


def _scan(lang: str) -> list[Chapter]:
    found: list[Chapter] = []
    seen: dict[str, Path] = {}
    for directory, module in _dirs(lang):
        for path in sorted(directory.glob("*.md")):
            try:
                chapter = _read(path, module)
            except OSError:
                continue
            if chapter is None:
                continue
            if chapter.slug in seen:
                message = f"Manual chapter {path} repeats the address of {seen[chapter.slug]}"
                if message not in _told:
                    _told.add(message)
                    log.error(message)
                continue
            seen[chapter.slug] = path
            found.append(chapter)
    return found


def all_chapters(lang: str = DEFAULT_LANG, *, fresh: bool = False) -> list[Chapter]:
    """Every chapter in reading order: those of the language, and of the default language
    where the language has no chapter with that address yet. A file that cannot be read
    as a chapter is logged and left out, so that one bad file does not take the manual
    (or, through the help button, every page) away; the tests refuse such files.

    The list is put together at most once in ``RECHECK_SECONDS`` (every page asks for it);
    ``fresh`` looks at the files now. Do not change the list: it is shared."""
    now = time.monotonic()
    cached = _lists.get(lang)
    if cached is not None and not fresh and now - cached[0] < RECHECK_SECONDS:
        return cached[1]
    found = _scan(lang)
    if lang != DEFAULT_LANG:
        own = {c.slug for c in found}
        found += [c for c in _scan(DEFAULT_LANG) if c.slug not in own]
    order = {key: i for i, key in enumerate(SECTIONS)}
    chapters = sorted(found, key=lambda c: (order[c.section], c.order, c.slug))
    _lists[lang] = (now, chapters)
    return chapters


def audiences_of(actor: Actor) -> frozenset[str]:
    if actor.role == Role.ATHLETE:
        return frozenset({"all", "cabinet"})
    if actor.is_admin:
        return frozenset(AUDIENCES)
    return frozenset({"all", "staff", "cabinet"})


def _module_usable(
    db: Session,
    actor: Actor,
    access: ModuleAccess | None,
    name: str,
    in_menu: Callable[[str], bool],
) -> bool:
    """Whether this person can use the module, and so read its chapters."""
    spec = registry.get(name)
    if (
        spec is None
        or access is None
        or not access.is_enabled(name, actor.role)
        or module_hidden(db, actor, name)
    ):
        return False
    role = actor.role.value if actor.role is not None else ""
    # An entry that names no role is the staff's: a cabinet has only the entries that name it.
    entries = [
        n for n in spec.nav if role in n.roles or (not n.roles and actor.role != Role.ATHLETE)
    ]
    return not entries or any(in_menu(n.href) for n in entries)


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

    chapters = all_chapters(lang)
    audiences = audiences_of(actor)
    access = ModuleAccess(db, actor.club_id) if actor.club_id is not None else None
    in_menu = {n.href for n in visible_nav_items(db, actor, perms)} if access else set()
    usable: dict[str, bool] = {}

    def module_on(name: str) -> bool:
        if name not in usable:
            usable[name] = _module_usable(db, actor, access, name, in_menu.__contains__)
        return usable[name]

    return [
        c for c in chapters if c.audience in audiences and (c.module is None or module_on(c.module))
    ]


def _parts(path: str) -> list[str]:
    return [part for part in path.split("/") if part]


def _closeness(declared: str, path: str) -> tuple[int, int] | None:
    """How exactly a declared page names this one: its parts, and those of them that are
    not ``*``; None when it is another page. "/" is the home page only, not a prefix of
    everything."""
    want, have = _parts(declared), _parts(path)
    if not want:
        return (0, 0) if not have else None
    if len(want) > len(have) or any(w not in ("*", h) for w, h in zip(want, have, strict=False)):
        return None
    return len(want), sum(w != "*" for w in want)


def chapters_for_path(chapters: list[Chapter], path: str) -> list[Chapter]:
    """The chapters that explain the page, the one that names it most exactly first."""
    found = []
    for c in chapters:
        close = [x for p in c.paths if (x := _closeness(p, path)) is not None]
        if close:
            found.append((max(close), c))
    # A stable sort: of two equally exact ones the first in reading order.
    return [c for _, c in sorted(found, key=lambda x: x[0], reverse=True)]


def chapter_for_path(chapters: list[Chapter], path: str) -> Chapter | None:
    """The chapter that explains the page: the longest declared prefix wins."""
    return next(iter(chapters_for_path(chapters, path)), None)


def page_help(
    db: Session, actor: Actor, perms: PermissionService, path: str, lang: str = DEFAULT_LANG
) -> str:
    """Where the help of a page leads: the chapter about the page that this person may read
    (the same rules as ``visible_chapters``), or the table of contents."""
    # Imported here: the page helpers import this module for the help button.
    from app.core.web.templating import visible_nav_items

    audiences = audiences_of(actor)
    access = ModuleAccess(db, actor.club_id) if actor.club_id is not None else None

    def in_menu(href: str) -> bool:
        return bool(visible_nav_items(db, actor, perms, only=href))

    for c in chapters_for_path([c for c in all_chapters(lang) if c.audience in audiences], path):
        if c.module is None or _module_usable(db, actor, access, c.module, in_menu):
            return c.href
    return "/help"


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
