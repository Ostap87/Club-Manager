"""Domain errors shared by core and modules."""

from __future__ import annotations


class ValidationFailed(Exception):
    """User input rejected. ``errors`` maps a field name (or ``_`` for the whole form) to
    an i18n message key."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(errors)
        self.errors = errors


class NotAuthenticated(Exception):
    pass
