"""Text that is no text, refused before any route sees it (a dependency of the whole
application, like the check of the form token).

JSON may name half of a character (``"\\ud800"``): no database, file or answer can hold it, so
the request would fail wherever it is used first. It is refused with 422. A zero byte in the
address names no record: 404. (One in a body is
refused by the database that minds it, with the same 422: ``DataError`` in ``app/main.py``.)
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request

from app.core.errors import ValidationFailed
from app.core.tenancy import NotFound


def _broken(value: Any) -> bool:
    waiting = [value]
    while waiting:
        v = waiting.pop()
        if isinstance(v, str):
            if any("\ud800" <= ch <= "\udfff" for ch in v):
                return True
        elif isinstance(v, dict):
            waiting += [*v, *v.values()]
        elif isinstance(v, list):
            waiting += v
    return False


async def readable_text(request: Request) -> None:
    if "\x00" in request.scope["path"]:
        raise NotFound("a zero byte in the address")
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    kind = request.headers.get("content-type", "json").lower()
    if "json" not in kind:
        return  # a form and a file name no characters this way
    body = await request.body()
    if b"\\ud" not in body and b"\\uD" not in body:
        return  # nearly always
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return  # not JSON: the route says so
    if _broken(value):
        raise ValidationFailed({"_": "error.bad_request"})
