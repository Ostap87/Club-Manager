from __future__ import annotations

import pytest

from app.core.auth.passwords import (
    hash_password,
    password_policy_errors,
    verify_password,
)


def test_hash_roundtrip_and_unknown_user() -> None:
    h = hash_password("Correct-Horse-9")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "Correct-Horse-9")
    assert not verify_password(h, "wrong")
    assert not verify_password(None, "anything")


@pytest.mark.parametrize(
    ("password", "expected"),
    [
        ("short1!", "auth.password.too_short"),
        ("ivan-the-coach-2026", "auth.password.contains_username"),
        (" leading-space-pass", "auth.password.whitespace"),
        ("aaaaaaaaaaaabbbb", "auth.password.too_simple"),
    ],
)
def test_policy_violations(password: str, expected: str) -> None:
    assert expected in password_policy_errors(password, min_length=12, username="ivan")


def test_policy_accepts_good_password() -> None:
    assert password_policy_errors("Strong-Pass-2026", min_length=12, username="ivan") == []
