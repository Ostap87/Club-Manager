"""Change requests: coach "propose" edits that wait for admin approval.

Modules contribute a :class:`ChangeHandler` per entity type through the
``change.handler`` extension point. Core
stores the proposal, renders the before/current/proposed diff and calls the handler to
apply it on approval, so core never knows module internals.
"""

from app.core.changes.handlers import ChangeHandler, DiffRow, handlers
from app.core.changes.service import ChangeRequestService, ChangeView

__all__ = ["ChangeHandler", "ChangeRequestService", "ChangeView", "DiffRow", "handlers"]
