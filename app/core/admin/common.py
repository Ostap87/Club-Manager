"""Helpers the admin pages share: the answer to a refused change."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from fastapi.responses import Response

from app.core.errors import ValidationFailed


def _cell_error(page: Any, e: ValidationFailed) -> Response:
    return page.toast(  # type: ignore[no-any-return]
        Response(status_code=422), next(iter(e.errors.values())), level="error"
    )


def _unprocessable(e: ValidationFailed) -> HTTPException:
    return HTTPException(422, detail={"errors": e.errors})
