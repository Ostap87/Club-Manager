"""What a person looked for stays out of the access log.

A list keeps its filters in the address, so that the page can be opened again; the server
writes every address into the access log, which more people read than the list. The
values of the parameters that may hold a name, a phone or a birth date are written as
``***``: ``GET /athletes?q=***&status=active``.
"""

from __future__ import annotations

import logging
import re

# "q" is the search line of every list; the rest are the parameters of forms sent by GET.
PERSONAL = (
    "q",
    "f\\.q",
    "f\\.born\\.(?:min|max)",
    "\\w*name",
    "\\w*phone",
    "\\w*email",
    "\\w*birth\\w*",
    "\\w*patronymic",
    "text",
)
_VALUE = re.compile(rf"([?&](?:{'|'.join(PERSONAL)})=)[^&\s\"]+", re.IGNORECASE)


# The address a sign-in or a confirmation leads back to, encoded once or more: its page is
# kept, its parameters are not.
_NEXT = re.compile(r"([?&]next=[^&\s\"]*?%(?:25)*3F)[^&\s\"]+", re.IGNORECASE)


def mask(text: str) -> str:
    return _NEXT.sub(r"\1***", _VALUE.sub(r"\1***", text))


class MaskPersonalQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(mask(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = mask(record.msg)
        return True


def install_query_mask() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, MaskPersonalQuery) for f in logger.filters):
        logger.addFilter(MaskPersonalQuery())
