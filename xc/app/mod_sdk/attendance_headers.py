"""Shared attendance header matching exposed to independently packaged Mods."""

from typing import TYPE_CHECKING, Any

from app.mod_sdk.attendance import _engine_export

if TYPE_CHECKING:
    from attendance_engine.header_resolver import (
        ResolvedHeader,
        llm_enabled_by_env,
        resolve_daily_stats_header,
        resolve_raw_records_header,
    )

__all__ = [
    "ResolvedHeader",
    "llm_enabled_by_env",
    "resolve_daily_stats_header",
    "resolve_raw_records_header",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(name)
    return _engine_export("header_resolver", name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
