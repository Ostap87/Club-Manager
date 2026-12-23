"""The place where a sensitive step asks the person to confirm who they are.

The routes that show or change the recovery key of the backups, set the limits of the
warnings about many opened cards or remove data after its period take ``SensitiveStep``.
Here it asks for nothing beyond the page's own right. The package that brings the
confirmation (``app.core.auth.confirm``) plugs in at this one place: ``SensitiveStep``
becomes its ``Confirmed`` and every such route asks at once.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends


def sensitive_step() -> None:
    """Replaced by the confirmation of identity (see the module's text)."""


SensitiveStep = Annotated[None, Depends(sensitive_step)]
