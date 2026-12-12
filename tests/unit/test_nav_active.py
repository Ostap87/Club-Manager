import pytest

from app.core.web.templating import nav_active


@pytest.mark.parametrize(
    ("path", "href", "expected"),
    [
        ("/me", "/me", True),
        ("/me/notifications", "/me", True),
        ("/medical", "/me", False),
        ("/membership/plans", "/me", False),
        ("/athletes/123/edit", "/athletes", True),
        ("/", "/", True),
        ("/athletes", "/", False),
    ],
)
def test_nav_active_matches_whole_segments(path: str, href: str, expected: bool) -> None:
    assert nav_active(path, href) is expected
