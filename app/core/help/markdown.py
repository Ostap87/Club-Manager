"""A small Markdown renderer for the user manual.

The manual is written by the project itself, so only the subset it needs is understood,
and nothing else gets through: every piece of text is escaped and raw HTML is not
supported at all. That makes the result safe to put into a page as it is.

Blocks (separated by blank lines):

- ``## Heading`` and ``### Heading``;
- paragraphs;
- lists: ``- item`` and ``1. item``; lines indented under an item belong to it (more
  text, a picture, a nested list);
- a picture on a line of its own: ``![What is shown](file.webp)``;
- a note: lines starting with ``>``; the first line may name its kind:
  ``> [!TIP]``, ``> [!NOTE]``, ``> [!WARNING]``, ``> [!EXAMPLE]``;
- a table: lines starting with ``|``, the second one being ``|---|---|``;
- ``---``: a line across the page.

Inside a line: ``**bold**``, ``*italic*``, `` `code` ``, ``[text](address)``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

NOTE_KINDS = ("tip", "note", "warning", "example")
# Notes and lists inside each other: deeper than this the text is shown as it is.
MAX_DEPTH = 12
# Addresses a link may have: a page of the application, a place on the page, the web, mail.
SAFE_LINK = re.compile(r"^(/(?!/)|#|https://|http://|mailto:)")

_LIST_ITEM = re.compile(r"^(-|\d+\.)\s+(.*)$")
_IMAGE = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)\)$")
_HEADING = re.compile(r"^(#{2,3})\s+(.+?)\s*$")
_NOTE_KIND = re.compile(r"^\[!([A-Za-z]+)\]\s*$")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])")


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    anchor: str


@dataclass(frozen=True)
class Picture:
    """Where a picture is and how large it is (0: not known)."""

    url: str
    width: int = 0
    height: int = 0


@dataclass
class Rendered:
    html: str
    headings: list[Heading]
    images: list[str]  # file names the text refers to, found or not


def _marks(escaped: str) -> str:
    """Links, bold and italic in a piece of escaped text."""
    # The opening tags of links are kept aside while bold and italic are found, so that a
    # star inside an address is never taken for a mark.
    opened: list[str] = []

    def link(m: re.Match[str]) -> str:
        href = m.group(2)
        if not SAFE_LINK.match(href) or "\\" in href:
            return m.group(0)
        outside = href.startswith("http")
        extra = ' target="_blank" rel="noopener noreferrer"' if outside else ""
        opened.append(f'<a href="{href}"{extra}>')
        return f"\x00{len(opened) - 1}\x00{m.group(1)}\x01"

    s = _LINK.sub(link, escaped)
    s = _BOLD.sub(r"<strong>\1</strong>", s)
    s = _ITALIC.sub(r"<em>\1</em>", s)
    s = re.sub(r"\x00(\d+)\x00", lambda m: opened[int(m.group(1))], s)
    return s.replace("\x01", "</a>")


def inline(text: str) -> str:
    """One line of text: escaped, with bold, italic, code and links."""
    parts = text.replace("\x00", "").replace("\x01", "").split("`")
    out: list[str] = []
    for i, part in enumerate(parts):
        # Odd pieces are between backticks, unless the last backtick has no pair.
        if i % 2 == 1 and i < len(parts) - 1:
            out.append(f"<code>{escape(part)}</code>")
        else:
            out.append(_marks(escape("`" + part if i % 2 == 1 else part)))
    return "".join(out)


class _Renderer:
    def __init__(
        self,
        picture: Callable[[str], Picture | None],
        note_label: Callable[[str], str],
        anchor_prefix: str,
        lazy: bool,
    ) -> None:
        self.lazy = lazy
        self.picture = picture
        self.note_label = note_label
        self.anchor_prefix = anchor_prefix
        self.headings: list[Heading] = []
        self.images: list[str] = []
        self.depth = 0

    # ---- blocks ------------------------------------------------------------------------

    def blocks(self, lines: list[str]) -> str:
        if self.depth >= MAX_DEPTH:
            return f"<p>{inline(' '.join(x.strip() for x in lines if x.strip()))}</p>"
        self.depth += 1
        try:
            return self._blocks(lines)
        finally:
            self.depth -= 1

    def _blocks(self, lines: list[str]) -> str:
        out: list[str] = []
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            stripped = line.strip()
            if stripped == "---":
                out.append("<hr>")
                i += 1
            elif m := _HEADING.match(stripped):
                out.append(self.heading(len(m.group(1)), m.group(2)))
                i += 1
            elif m := _IMAGE.match(stripped):
                out.append(self.image(m.group(1), m.group(2)))
                i += 1
            elif stripped.startswith(">"):
                j = i
                while j < n and lines[j].strip().startswith(">"):
                    j += 1
                out.append(self.note([_unquote(x) for x in lines[i:j]]))
                i = j
            elif stripped.startswith("|") and i + 1 < n and _TABLE_RULE.match(lines[i + 1].strip()):
                j = i
                while j < n and lines[j].strip().startswith("|"):
                    j += 1
                out.append(self.table(lines[i:j]))
                i = j
            elif _LIST_ITEM.match(stripped) and not line.startswith(" "):
                j = self.list_end(lines, i)
                out.append(self.items(lines[i:j]))
                i = j
            else:
                j = i
                while j < n and lines[j].strip() and not self.starts_block(lines, j, first=j == i):
                    j += 1
                out.append(f"<p>{inline(' '.join(x.strip() for x in lines[i:j]))}</p>")
                i = j
        return "\n".join(out)

    @staticmethod
    def starts_block(lines: list[str], j: int, *, first: bool) -> bool:
        """Whether line ``j`` ends the paragraph before it."""
        if first:
            return False
        s = lines[j].strip()
        return bool(
            s == "---"
            or s.startswith((">", "|"))
            or _HEADING.match(s)
            or _IMAGE.match(s)
            or (_LIST_ITEM.match(s) and not lines[j].startswith(" "))
        )

    @staticmethod
    def list_end(lines: list[str], start: int) -> int:
        """The list runs while lines are its items (numbered or not, as the first one),
        indented lines, or single blank lines followed by more of the list."""
        numbered = lines[start][0].isdigit()

        def more(line: str) -> bool:
            if line.startswith(" "):
                return bool(line.strip())
            return bool(_LIST_ITEM.match(line)) and line[0].isdigit() == numbered

        j = start
        n = len(lines)
        while j < n:
            if not lines[j].strip():
                if j + 1 < n and more(lines[j + 1]):
                    j += 1
                    continue
                break
            if not more(lines[j]):
                break
            j += 1
        return j

    def items(self, lines: list[str]) -> str:
        if not lines:
            return ""
        ordered = bool(re.match(r"^\d+\.", lines[0]))
        items: list[list[str]] = []
        for line in lines:
            m = _LIST_ITEM.match(line) if not line.startswith(" ") else None
            if m:
                items.append([m.group(2)])
            elif items:
                items[-1].append(line)
        tag = "ol" if ordered else "ul"
        out = [f"<{tag}>"]
        for item in items:
            head, rest = item[0], _dedent(item[1:])
            # Plain continuation lines join the item's first line; anything else (a
            # blank line, a nested list, a picture) is rendered as blocks under it.
            k = 0
            while k < len(rest) and rest[k].strip() and not self.starts_block(rest, k, first=False):
                head += " " + rest[k].strip()
                k += 1
            body = self.blocks(rest[k:])
            out.append(f"<li>{inline(head)}{body}</li>")
        out.append(f"</{tag}>")
        return "\n".join(out)

    def heading(self, level: int, text: str) -> str:
        anchor = f"{self.anchor_prefix}{len(self.headings) + 1}"
        self.headings.append(Heading(level, text, anchor))
        return f'<h{level} id="{anchor}">{inline(text)}</h{level}>'

    def image(self, alt: str, name: str) -> str:
        self.images.append(name)
        found = self.picture(name)
        if found is None:  # the picture is not made yet: the text stands without it
            return ""
        caption = f"<figcaption>{inline(alt)}</figcaption>" if alt else ""
        size = f' width="{found.width}" height="{found.height}"' if found.width else ""
        # A picture of a phone screen is much taller than wide: it is shown narrow.
        tall = ' class="manual-tall"' if found.height > 1.4 * found.width else ""
        lazy = ' loading="lazy"' if self.lazy else ""
        return (
            f'<figure{tall}><img src="{escape(found.url)}" alt="{escape(alt)}"{size}{lazy}>'
            f"{caption}</figure>"
        )

    def note(self, lines: list[str]) -> str:
        kind = "note"
        if lines and (m := _NOTE_KIND.match(lines[0].strip())):
            name = m.group(1).lower()
            if name in NOTE_KINDS:
                kind = name
            lines = lines[1:]
        label = escape(self.note_label(kind))
        return (
            f'<aside class="manual-note manual-note-{kind}">'
            f'<p class="manual-note-label">{label}</p>{self.blocks(lines)}</aside>'
        )

    @staticmethod
    def table(lines: list[str]) -> str:
        rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in lines]
        head, body = rows[0], rows[2:]
        out = ['<div class="manual-table"><table>', "<thead><tr>"]
        out += [f"<th>{inline(c)}</th>" for c in head]
        out.append("</tr></thead><tbody>")
        for row in body:
            out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
        out.append("</tbody></table></div>")
        return "".join(out)


def _unquote(line: str) -> str:
    s = line.strip()[1:]
    return s[1:] if s.startswith(" ") else s


def _dedent(lines: list[str]) -> list[str]:
    widths = [len(x) - len(x.lstrip(" ")) for x in lines if x.strip()]
    cut = min(widths, default=0)
    return [x[cut:] if x.strip() else "" for x in lines]


def render(
    text: str,
    *,
    picture: Callable[[str], Picture | None] = lambda name: None,
    note_label: Callable[[str], str] = lambda kind: kind,
    anchor_prefix: str = "s",
    lazy: bool = True,
) -> Rendered:
    """``lazy``: pictures are loaded when the reader scrolls to them. Not for a page
    that is going to be printed: a printer does not scroll."""
    r = _Renderer(picture, note_label, anchor_prefix, lazy)
    return Rendered(r.blocks(_lines(text)), r.headings, r.images)


def _lines(text: str) -> list[str]:
    """The lines of a text with their indent in plain spaces (a text pasted from an
    office program may be indented with other kinds of space)."""
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.replace("\t", "    ")
        body = line.lstrip()
        out.append(" " * (len(line) - len(body)) + body.rstrip())
    return out


def plain(text: str) -> str:
    """The text without the marks, for searching."""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    s = _LINK.sub(r"\1", s)
    s = re.sub(r"^\s*(>|#{2,3}|-|\d+\.|\|)\s?", "", s, flags=re.M)
    s = re.sub(r"\[![A-Za-z]+\]", "", s)
    return re.sub(r"[*`|]", "", s)
