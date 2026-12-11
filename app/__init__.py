"""Nexus research application package."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .app import main as main, main_dev as main_dev

__all__ = ["main"]


def __getattr__(name: str):
    if name in ("main", "main_dev"):
        from . import app

        return getattr(app, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
