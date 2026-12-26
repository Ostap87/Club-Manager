"""Pages that open without signing in, contributed by modules.

Core mounts a module's ``web_router`` and ``api_router`` behind ``module_guard``, which
needs a signed-in person. A page for somebody who has no account (the public form of
the trials module, opened through a long random link) cannot sit there, so a module
puts such routers on the extension point ``core.public_router``: a list of
``APIRouter`` objects with full paths (``/api/v1/...`` included). Core mounts them as
they are, without the module guard and without a prefix; they keep the application's
global dependencies (``verify_csrf``) and middleware.

Because no guard stands in front of them, the routes themselves must:

* find the club from the secret in the address, and answer 404 when the link is unknown,
  replaced, switched off, or when the module is switched off for that club
  (``ModuleAccess(...).is_enabled``);
* show nothing that tells whether a person exists in the database;
* limit how often they can be called.
"""

from __future__ import annotations

from fastapi import FastAPI

from app.core.modules.registry import ModuleRegistry
from app.core.web.release import APIRouter

PUBLIC_ROUTER_EXTENSION_POINT = "core.public_router"


def mount_public_routers(app: FastAPI, registry: ModuleRegistry) -> None:
    """Mount the public routers of the installed modules."""
    for module, router in registry.extensions(PUBLIC_ROUTER_EXTENSION_POINT):
        if not isinstance(router, APIRouter):
            raise TypeError(f"{module}: {PUBLIC_ROUTER_EXTENSION_POINT} items must be APIRouter")
        app.include_router(router)
