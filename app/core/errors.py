"""Domain errors shared by core and modules."""

from __future__ import annotations

from typing import Any


class ValidationFailed(Exception):
    """User input rejected. ``errors`` maps a field name (or ``_`` for the whole form) to
    an i18n message key."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(errors)
        self.errors = errors


class NeedsConfirmation(ValidationFailed):
    """The input is valid, but a person must confirm it first (a possible duplicate).
    The API answers 409 with ``{"detail": code, **payload}``; a page shows ``template``
    (it finds this exception as ``needs``) and sends ``token`` back with the confirmation.
    Code that knows only :class:`ValidationFailed` refuses the input with ``errors``."""

    def __init__(
        self,
        code: str,
        payload: dict[str, Any],
        *,
        token: str,
        template: str,
        errors: dict[str, str],
    ) -> None:
        super().__init__(errors)
        self.code = code
        self.payload = payload
        self.token = token
        self.template = template

    def accepts(self, confirm: bool | str) -> bool:
        """``True`` (an API call) confirms whatever is found; a form's token only what
        the person was shown."""
        return confirm is True or (isinstance(confirm, str) and confirm == self.token)


class NotAuthenticated(Exception):
    pass
