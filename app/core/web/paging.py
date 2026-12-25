"""One page of a long list, with the filters kept in the links to the other pages.

    pager = paginate(rows, request.query_params.get("page"), "/membership", {"tab": tab})
    page.render(..., rows=pager.rows, pager=pager)

The template ends the list with ``core/partials/_pager.html``. ``page=all`` shows every row
at once: to print the list or to search in it with the browser. A list longer than
``ALL_ROWS`` has only its pages.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

PAGE_ROWS = 20  # rows of one page: about two screens of a phone
ALL = "all"
ALL_ROWS = 1000  # so many at most are shown at once: every athlete of a big club


@dataclass(frozen=True)
class Pager[T]:
    rows: Sequence[T]
    total: int
    page: int = 1
    pages: int = 1
    everything: bool = False  # all the rows are shown on request
    base: str = ""
    params: Sequence[tuple[str, str]] = field(default_factory=tuple)

    @property
    def can_all(self) -> bool:
        return self.total <= ALL_ROWS

    def url(self, page: int | str) -> str:
        """The address of another page (or ``"all"``): the same filters."""
        extra = [] if page == 1 else [("page", str(page))]
        query = urlencode([*self.params, *extra])
        return f"{self.base}?{query}" if query else self.base

    @property
    def here(self) -> str:
        """The address of this very page: where a form of a row returns to."""
        return self.url(ALL if self.everything else self.page)


def paginate[T](
    rows: Sequence[T],
    page: str | None,
    base: str,
    params: Mapping[str, Any] | Iterable[tuple[str, Any]] = (),
    *,
    size: int = PAGE_ROWS,
) -> Pager[T]:
    """The rows of ``page`` (a number from the address, forgiving: nonsense is the first
    page, past the end the last one). Empty parameters are left out of the links."""
    items = params.items() if isinstance(params, Mapping) else params
    kept = tuple((k, str(v)) for k, v in items if v not in (None, "", False))
    total = len(rows)
    pages = max(1, -(-total // size))
    if page == ALL and total <= ALL_ROWS:
        return Pager(rows, total, 1, pages, pages > 1, base, kept)
    text = page or ""
    number = int(text) if text.isascii() and text.isdigit() and len(text) < 10 else 1
    number = min(max(number, 1), pages)
    return Pager(rows[(number - 1) * size : number * size], total, number, pages, False, base, kept)
