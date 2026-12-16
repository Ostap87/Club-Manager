"""What the search of the top bar finds in this module (``app.core.search``).

Stage 2, task B fills this list with two entities. "athletes": every word of the query in
the last name, first name, patronymic or nickname; the phone (digits only) and the
e-mail are matched only for a viewer who may read contacts; a coach finds the athletes
of the assigned clubs only. "clubs": the member clubs by name, short name or city, never
a deleted one. Both need ``athlete.core.read`` and the section "nav:/athletes".

Until task B the list is empty and the quick search of ``quick.py`` is in use.
"""

from app.core.search import SearchEntity

SEARCH: list[SearchEntity] = []
