"""TOTP primitives: encryption at rest, time window, replay guard, recovery codes, QR."""

from __future__ import annotations

import pytest

from app.core.auth import totp

KEY = "unit-test-app-secret-0123456789abcdef"


def test_secret_round_trip_and_wrong_key() -> None:
    secret = totp.new_secret()
    stored = totp.encrypt_secret(secret, KEY)
    assert secret not in stored
    assert stored.startswith("f1:")
    assert len(stored) <= 255
    assert totp.decrypt_secret(stored, KEY) == secret
    with pytest.raises(totp.SecretUnreadable):
        totp.decrypt_secret(stored, "another-key-entirely-0123456789")
    with pytest.raises(totp.SecretUnreadable):
        totp.decrypt_secret(secret, KEY)  # a plain value is never accepted


def test_window_is_plus_minus_one_step() -> None:
    secret = totp.new_secret()
    now = 1_800_000_000.0
    step = totp.current_step(now)
    for delta in (-1, 0, 1):
        assert (
            totp.matching_step(secret, totp.code_at(secret, step + delta), last_step=None, now=now)
            == step + delta
        )
    for delta in (-3, 2):
        assert (
            totp.matching_step(secret, totp.code_at(secret, step + delta), last_step=None, now=now)
            is None
        )


def test_replay_of_the_same_step_is_refused() -> None:
    secret = totp.new_secret()
    now = 1_800_000_000.0
    code = totp.code_at(secret, totp.current_step(now))
    step = totp.matching_step(secret, code, last_step=None, now=now)
    assert step is not None
    assert totp.matching_step(secret, code, last_step=step, now=now) is None


def test_code_format_is_checked() -> None:
    secret = totp.new_secret()
    assert totp.matching_step(secret, "abc123", last_step=None) is None
    assert totp.matching_step(secret, "", last_step=None) is None
    code = totp.code_at(secret, totp.current_step())
    assert totp.matching_step(secret, f"{code[:3]} {code[3:]}", last_step=None) is not None


def test_recovery_codes_are_hashed_and_normalised() -> None:
    codes = totp.new_recovery_codes()
    assert len(codes) == 10
    assert len(set(codes)) == 10
    code = codes[0]
    hashed = totp.hash_recovery_code(code)
    assert code.replace("-", "") not in hashed
    assert totp.recovery_code_matches(hashed, code)
    assert totp.recovery_code_matches(hashed, code.upper().replace("-", " "))
    assert not totp.recovery_code_matches(hashed, codes[1])


def test_qr_is_local_svg() -> None:
    uri = totp.provisioning_uri(totp.new_secret(), "admin", "Sport Club Manager")
    assert uri.startswith("otpauth://totp/")
    svg = totp.qr_svg(uri)
    assert svg.startswith("<svg") and "http" not in svg.split(">", 1)[1]
