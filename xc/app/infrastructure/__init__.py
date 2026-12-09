"""基础设施层。独立工具可直接加载所需的子模块。"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .database.database_manager import DatabaseManager
    from .session.session_manager import SessionManager

__all__ = ["DatabaseManager", "SessionManager"]


def __getattr__(name: str) -> Any:
    if name == "DatabaseManager":
        from .database.database_manager import DatabaseManager

        return DatabaseManager
    if name == "SessionManager":
        from .session.session_manager import SessionManager

        return SessionManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
