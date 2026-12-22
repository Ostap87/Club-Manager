"""Plain contact addresses use the same rules as account addresses."""

import pytest

from app.modules.athletes.domain import normalize_email


@pytest.mark.parametrize(
    "bad",
    ['a"b<script>@x.com', "a@-x.org", ".a@x.org", "a@x..org", "a,b@x.org", "a\x00@x.org"],
)
def test_invalid_contact_email(bad: str) -> None:
    with pytest.raises(ValueError):
        normalize_email(bad)


def test_contact_email_alias() -> None:
    assert normalize_email(" Coach+Team@Example.Org ") == "coach+team@example.org"
