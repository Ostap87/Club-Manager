"""What the search of the top bar finds in this module (``app.core.search``).

Stage 2, task B fills this list with the entity "groups": training groups by name, for
users with ``training.group.read``; a coach finds the groups that the list of groups
shows to that coach.

Until task B the list is empty.
"""

from app.core.search import SearchEntity

SEARCH: list[SearchEntity] = []
