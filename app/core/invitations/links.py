"""The address of an invitation link, how the administrator's page gets to show it once
after a redirect, and keeping the token out of the access log."""

from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.context import Actor
from app.core.invitations.service import InvitationService
from app.core.models import Invitation

LINK_COOKIE = "scm_invite_link"
LINK_COOKIE_PATH = "/admin/users"
LINK_COOKIE_SECONDS = 600
# ``/api/v1/invitations/accept`` carries no token (it is in the body) and stays readable.
_TOKEN_IN_PATH = re.compile(
    r"(/invite/|/password/reset/|/sign-in/not-me/|/api/v1/invitations/(?!accept(?:[/?#\s\"]|$)))"
    r"[^/?#\s\"]+"
)


def _local(host: str) -> bool:
    """A host other devices cannot reach: localhost, loopback, the "any" address."""
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def invite_link(request: Request, settings: Settings, token: str) -> tuple[str, bool]:
    """The address to give to the invited person, and whether it only works on this
    computer (the administrator opened the application as ``localhost``)."""
    base = (settings.public_url or str(request.base_url)).rstrip("/")
    return f"{base}/invite/{token}", _local(urlsplit(base).hostname or "")


def stash_link(
    response: Response,
    settings: Settings,
    inv: Invitation,
    token: str,
    path: str = LINK_COOKIE_PATH,
) -> None:
    """Hand the new link to the next page view. The token is known only now and must not
    travel in an address; a short-lived HttpOnly cookie carries it over the redirect, so
    reloading the page neither repeats the request nor loses the link at once."""
    response.set_cookie(
        LINK_COOKIE,
        f"{inv.id}.{token}",
        max_age=LINK_COOKIE_SECONDS,
        path=path,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
    )


def forget_link(response: Response, path: str = LINK_COOKIE_PATH) -> None:
    response.delete_cookie(LINK_COOKIE, path=path)


def stashed_link(
    request: Request, db: Session, settings: Settings, actor: Actor
) -> dict[str, Any] | None:
    """The link to show on the users page, while its invitation is still waiting."""
    invitation_id, _, token = (request.cookies.get(LINK_COOKIE) or "").partition(".")
    if not invitation_id or not token:
        return None
    inv, state = InvitationService(db, settings).lookup(token)
    if inv is None or inv.id != invitation_id or inv.club_id != actor.club_id:
        return None
    if state != "pending":
        return None
    url, local = invite_link(request, settings, token)
    return {"url": url, "local": local, "invitation": inv}


class MaskInviteToken(logging.Filter):
    """``GET /invite/<token>`` in the access log becomes ``GET /invite/***`` (the same for
    ``/password/reset/<token>``, ``/sign-in/not-me/<token>`` and the API's
    ``/api/v1/invitations/<token>``): the token works until it is used, and logs are read
    by more people than invitations."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_PATH.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_PATH.sub(r"\1***", record.msg)
        return True


def install_log_mask() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, MaskInviteToken) for f in logger.filters):
        logger.addFilter(MaskInviteToken())
