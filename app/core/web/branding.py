"""The club's logo: the picture itself and its upload on the page of club options.

Stage 2, task C fills this router. The final behaviour: ``GET /branding/logo?v=...``
serves the logo as a PNG with a long cache: the club of the session, or, with nobody
signed in, the only club of the installation (404 when there are several).
``POST /admin/branding/logo`` (administrators only) takes a JPEG, PNG or WebP of at least
128 x 128 pixels and the plate under it, fits the picture whole into a square and keeps
it; ``POST /admin/branding/logo/delete`` removes the file, and the standard mark returns.
Both are recorded in the audit log.

Until task C: no routes. The router is already mounted in ``app/main.py``.
"""

from __future__ import annotations

from fastapi import APIRouter

web = APIRouter(include_in_schema=False)
