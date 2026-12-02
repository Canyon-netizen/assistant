"""app.backend — 包。"""
from __future__ import annotations

__all__ = ["create_app", "main"]


def __getattr__(name: str):
    if name in ("create_app", "main"):
        from . import server

        value = getattr(server, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
