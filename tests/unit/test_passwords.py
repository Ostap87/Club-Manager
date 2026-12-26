from __future__ import annotations

import pytest

from app.core.auth.passwords import (
    generate_password,
    hash_password,
    password_policy_errors,
    verify_password,
)
from tests.conftest import REAL_HASHER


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
        ("no-upper-case-2026", "auth.password.no_upper"),
        ("NO-LOWER-CASE-2026", "auth.password.no_lower"),
        ("No-Digit-In-This-One", "auth.password.no_digit"),
    ],
)
def test_policy_violations(password: str, expected: str) -> None:
    assert expected in password_policy_errors(password, min_length=12, username="ivan")


def test_policy_accepts_good_password() -> None:
    assert password_policy_errors("Strong-Pass-2026", min_length=12, username="ivan") == []


def test_policy_counts_cyrillic_letters() -> None:
    assert password_policy_errors("Мій-чайник-2026", min_length=12) == []
    assert "auth.password.no_upper" in password_policy_errors("мій-пароль-2026", min_length=12)


def test_generated_passwords_pass_the_policy() -> None:
    seen = {generate_password() for _ in range(50)}
    assert len(seen) == 50
    assert all(len(p) == 16 and not password_policy_errors(p, min_length=12) for p in seen)


def test_the_program_hashes_with_the_full_cost() -> None:
    """The tests hash cheaply (tests/conftest.py); the program must not."""
    assert REAL_HASHER.memory_cost >= 64 * 1024
    assert REAL_HASHER.time_cost >= 3
