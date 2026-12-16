"""What the search of the top bar finds in this module (``app.core.search``).

Stage 2, task B fills this list with the entity "coaches": coaches by display name, for
users with ``coach.read``; the same people as the page of coaches shows to the viewer.

Until task B the list is empty.
"""

from app.core.search import SearchEntity

SEARCH: list[SearchEntity] = []
