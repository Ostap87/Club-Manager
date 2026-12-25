"""The pages of a long list: forgiving to the address, the filters stay in the links."""

from __future__ import annotations

import pytest

from app.core.web.paging import ALL_ROWS, PAGE_ROWS, paginate

ROWS = list(range(PAGE_ROWS * 2 + 5))


def test_every_row_is_on_one_page_and_only_one() -> None:
    pages = [paginate(ROWS, str(n), "/x").rows for n in (1, 2, 3)]
    assert [len(p) for p in pages] == [PAGE_ROWS, PAGE_ROWS, 5]
    assert [r for p in pages for r in p] == ROWS


@pytest.mark.parametrize(
    ("asked", "page"),
    [(None, 1), ("", 1), ("0", 1), ("-2", 1), ("x", 1), ("²", 1), ("9" * 40, 1), ("99", 3)],
)
def test_a_strange_number_never_breaks_the_page(asked: str | None, page: int) -> None:
    assert paginate(ROWS, asked, "/x").page == page
    assert paginate([], asked, "/x").rows == []


def test_links_keep_the_filters_and_leave_out_the_empty_ones() -> None:
    pager = paginate(ROWS, "2", "/x", {"tab": "all", "club": "", "plan": None, "q": "a b&c"})
    assert pager.url(3) == "/x?tab=all&q=a+b%26c&page=3"
    assert pager.url(1) == "/x?tab=all&q=a+b%26c"
    assert pager.here.endswith("&page=2")
    assert paginate(ROWS, "1", "/x").url(1) == "/x"


def test_all_rows_on_request() -> None:
    pager = paginate(ROWS, "all", "/x", {"tab": "all"})
    assert list(pager.rows) == ROWS and pager.everything
    assert pager.here == "/x?tab=all&page=all"
    # A list of one page has nothing to go back to.
    assert not paginate(ROWS[:3], "all", "/x").everything


def test_a_very_long_list_has_only_its_pages() -> None:
    assert paginate(range(ALL_ROWS), "all", "/x").everything
    pager = paginate(range(ALL_ROWS + 1), "all", "/x")
    assert len(pager.rows) == PAGE_ROWS and not pager.everything and not pager.can_all
