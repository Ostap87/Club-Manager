"""What the search of the top bar finds in this module (``app.core.search``).

Stage 2, task B fills this list with the entity "tournaments": tournaments by name,
location or organiser, for users with ``tournament.read``; the coming ones first, then
the past ones, newest first.

Until task B the list is empty.
"""

from app.core.search import SearchEntity

SEARCH: list[SearchEntity] = []
