"""static/js/phone-kinds.js is what scripts/phone_kinds.py makes of the installed library, so
the forms offer the messengers by the rule of the server (the rule itself is compared in a
browser: tests/e2e/test_contact_ways.py)."""

from __future__ import annotations

from scripts.phone_kinds import TARGET, script


def test_the_file_is_up_to_date() -> None:
    made = TARGET.read_bytes().replace(b"\r\n", b"\n").decode()
    assert made == script(), "run: python scripts/phone_kinds.py"
