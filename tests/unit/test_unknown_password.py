"""A password hash nobody knows the password of."""

import pytest
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.auth.passwords import needs_rehash, unknown_password_hash, verify_password


def test_it_is_a_whole_hash_that_fits_no_password() -> None:
    made = unknown_password_hash()
    assert made != unknown_password_hash()
    # Read and compared like any other (a mismatch, not a broken hash): it takes as long.
    with pytest.raises(VerifyMismatchError):
        PasswordHasher().verify(made, "Some-Password-1")
    assert not verify_password(made, "") and not needs_rehash(made)
