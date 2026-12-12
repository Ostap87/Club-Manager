"""Exchange module: data packages between installations of Sport Club Manager.

The ``module`` spec is loaded lazily, so other modules can import
``app.modules.exchange.extensions`` (to contribute field handlers) without pulling in
this module's tables, routes or settings when it is not installed.
"""

from __future__ import annotations

from typing import Any


def __getattr__(name: str) -> Any:
    if name == "module":
        from app.modules.exchange.spec import module

        return module
    raise AttributeError(name)
