"""Application services connecting the domain, storage, and Qt interface."""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .run_engine import RunEngine
    from .storage import WorkspaceRepository
    from .track import TrackController
    from .twin_feed import InstrumentStateStore

_MODULES = {
    "RunEngine": "run_engine",
    "TrackController": "track",
    "WorkspaceRepository": "storage",
    "InstrumentStateStore": "twin_feed",
}
__all__ = list(_MODULES)


def __getattr__(name):
    if name not in _MODULES:
        raise AttributeError(name)
    value = getattr(import_module(f".{_MODULES[name]}", __name__), name)
    globals()[name] = value
    return value
