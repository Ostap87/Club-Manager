"""The search of the top bar: the results of one entity.

Stage 2, task B fills this router. The final behaviour: ``GET /search?scope=<key>&q=<text>``
answers with the fragment of results (``core/_search_results.html``) of the entity
``scope`` (``app.core.search``): at most eight rows, the count for screen readers, a link
to the whole list where the entity has one, a hint under the minimum of characters and
"nothing found" with the other entities on offer. On every request it checks the role,
the module, the hidden sections and the permission: an unknown scope or one the user is
not offered answers 403 with no data, and so does every request of an account of an
athlete (the path is not among those open to that role).

Until task B: no routes (the athletes module answers ``GET /athletes/quick``). The router
is already mounted in ``app/main.py``.
"""

from __future__ import annotations

from fastapi import APIRouter

web = APIRouter(include_in_schema=False)
