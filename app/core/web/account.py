"""The page of personal settings ("my settings"): the user's own theme, hints and tours.

Stage 2, task A fills this router. The final behaviour: ``GET /account/settings`` shows,
to every role (also to an account of an athlete), the tab with the theme (light, dark or
"auto", kept with the account through ``app.core.personal``), the switch of the hints
(``app.core.hints``) and, for the staff, the automatic start of the guided tours and the
button that shows them all again. Every control saves at once: ``POST /account/settings``
takes one of ``theme=``, ``hints=`` or ``tours=`` and answers with a toast. The password
and the two-step sign-in stay on their own pages as the second tab.

Until task A: no routes. The router is already mounted in ``app/main.py``.
"""

from __future__ import annotations

from fastapi import APIRouter

web = APIRouter(include_in_schema=False)
