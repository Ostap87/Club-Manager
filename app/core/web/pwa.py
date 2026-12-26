"""The application on a phone's home screen: web manifest, service worker, offline page.

All three are public (a browser asks for them without the session) and say nothing
about the club's data. The service worker keeps only the files of the interface
(``/static``) and the offline page on the device; pages and API answers are never stored.
"""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from typing import Any

from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.deps import DbSession, SettingsDep
from app.core.config import Settings
from app.core.i18n import get_translator
from app.core.models import Club
from app.core.web.release import APIRouter
from app.core.web.templating import STATIC_DIR, static_url, templates

web = APIRouter(include_in_schema=False)

# Paths a browser must reach before anybody signed in (and before the first-run setup).
PUBLIC_PATHS = ("/manifest.webmanifest", "/sw.js", "/offline")

# The page background of the light theme: the splash screen and the bar above it.
BACKGROUND_COLOR = "#f5f5f7"
THEME_COLOR = BACKGROUND_COLOR
# The program's icon (scripts/make_icons.py), never a club's logo: the manifest is read
# before anybody signs in, and a home-screen icon is copied once, at installation.
ICONS = (
    ("img/icon-192.png", "192x192", "any"),
    ("img/icon-512.png", "512x512", "any"),
    ("img/icon-maskable-512.png", "512x512", "maskable"),
    ("img/icon-mono-512.png", "512x512", "monochrome"),
)


def app_title(db: Session, settings: Settings) -> str:
    """The name under the icon: ``SCM_APP_NAME``, else the club's name when the
    installation has exactly one club, else the name of the application."""
    if settings.app_name:
        return settings.app_name
    names = db.scalars(select(Club.name).limit(2)).all()
    if len(names) == 1 and names[0].strip():
        return names[0].strip()
    return get_translator(settings.default_locale).gettext("app.name")


def offline_html(settings: Settings) -> str:
    t = get_translator(settings.default_locale)
    template = templates().get_template("core/offline.html")
    return template.render({"_": t.gettext, "lang": t.lang})


@lru_cache(maxsize=4)
def _worker(offline: str) -> str:
    """The worker's script, stamped so that a browser installs it again (and takes the
    offline page again) when the script or the page changed."""
    source = (STATIC_DIR / "js" / "sw.js").read_text(encoding="utf-8")
    stamp = hashlib.sha256((source + offline).encode("utf-8")).hexdigest()[:12]
    return f'const VERSION = "{stamp}";\n{source}'


@web.get("/manifest.webmanifest")
def manifest(db: DbSession, settings: SettingsDep) -> Response:
    t = get_translator(settings.default_locale)
    name = app_title(db, settings)
    body: dict[str, Any] = {
        "id": "/",
        "name": name,
        "short_name": name,
        "description": t.gettext("app.tagline"),
        "lang": t.lang,
        "dir": "ltr",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "theme_color": THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "icons": [
            {"src": static_url(path), "sizes": sizes, "type": "image/png", "purpose": purpose}
            for path, sizes, purpose in ICONS
        ],
    }
    return JSONResponse(
        body, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"}
    )


@web.get("/sw.js")
def service_worker(settings: SettingsDep) -> Response:
    # Served from the root so that the worker's scope is the whole application.
    return Response(
        _worker(offline_html(settings)),
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@web.get("/offline")
def offline(settings: SettingsDep) -> Response:
    html = offline_html(settings)
    # The page is kept on the device without the style sheet, so its styles are inside it.
    # The browser allows exactly this text of them.
    style = html.partition("<style>")[2].partition("</style>")[0]
    digest = base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii")
    csp = (
        f"default-src 'self'; style-src 'sha256-{digest}'; object-src 'none'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return HTMLResponse(html, headers={"Content-Security-Policy": csp})
