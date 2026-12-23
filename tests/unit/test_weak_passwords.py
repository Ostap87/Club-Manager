"""Passwords made of what everybody tries first are refused; the list works offline."""

from __future__ import annotations

import pytest

from app.core.auth.passwords import generate_password, password_policy_errors
from app.core.auth.weak_passwords import LIST_FILE, is_weak

NAMES = ["Клуб Зоря", "Іван Петренко", "ivan.petrenko", "scm"]


@pytest.mark.parametrize(
    "password",
    [
        "Password2026!",
        "P@ssw0rd2026",
        "drowssaP12345",
        "Qwerty123456!",
        "1qaz2wsx3EDC",
        "Пароль123456",
        "Gfhjkm123456",  # the same word typed in the other keyboard layout
        "Йцукен123456",
        "Aaaa11112222",
        "Dynamo-Kyiv-1927",
        "Зоря-2026-2026",  # the club
        "Zoria-Klub-2026",  # the club in Latin letters
        "Petrenko19871987",  # the person
        "Petrenko-Ivan-1",
        "Scm-2026-Admin",
    ],
)
def test_guessable_passwords_are_refused(password: str) -> None:
    assert is_weak(password, NAMES)
    assert "auth.password.common" in password_policy_errors(password, min_length=12, names=NAMES)


@pytest.mark.parametrize(
    "password",
    [
        "Strong-Pass-2026",
        "Зелений-Чай-о-7-ранку",
        "Correct-Horse-9",
        "kx7Q9mRt2LwP",
        "Синій-Вагон-46-Олівець",
    ],
)
def test_a_phrase_of_uncommon_words_passes(password: str) -> None:
    assert password_policy_errors(password, min_length=12, names=NAMES) == []


def test_names_count_only_for_whom_they_are_known() -> None:
    assert not is_weak("Zoriana-Vesnianka-7", ["Клуб Зоря"])
    assert not is_weak("Vesnianka-2026")
    assert is_weak("Vesnianka-2026", ["Веснянка"])


def test_generated_passwords_are_never_refused() -> None:
    assert not [p for p in (generate_password() for _ in range(200)) if is_weak(p, NAMES)]


def test_a_very_long_password_is_checked_quickly() -> None:
    import time

    started = time.perf_counter()
    is_weak("Xy7" * 341, NAMES)
    assert time.perf_counter() - started < 2


def test_the_list_is_the_program_s_own_file() -> None:
    assert LIST_FILE.is_file() and LIST_FILE.stat().st_size < 20_000
