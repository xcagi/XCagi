"""
数据库管理基础设施

负责数据库连接和会话管理
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


class DatabaseManager:
    """
    数据库管理器

    负责：
    - 数据库连接管理
    - 会话创建和销毁
    - 连接池管理
    """

    def __init__(self, database_url: str | None = None, pool_size: int = 5, max_overflow: int = 10):
        self._database_url = database_url or os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://xcagi:xcagi@localhost:5432/xcagi",
        )
        # Legacy sizing arguments are retained for callers; the runtime's
        # XCAGI_DB_POOL_* settings now own the process-wide connection budget.
        self.get_engine()

    @contextmanager
    def get_session(self) -> Iterator[Session]:
        """
        获取数据库会话上下文管理器

        Yields:
            数据库会话

        Example:
            with db_manager.get_session() as session:
                session.query(User).all()
        """
        # SQLAlchemy owns commit, rollback and close for every exceptional exit,
        # including programming errors that must propagate to the caller.
        with self.get_session_factory().begin() as session:
            yield session

    def get_session_factory(self):
        """获取会话工厂"""
        return sessionmaker(bind=self.get_engine(), autocommit=False, autoflush=False)

    def get_engine(self) -> Engine:
        """Borrow the current authoritative engine for the configured URL."""
        from app.db import _get_engine_for_url

        return _get_engine_for_url(self._database_url)

    def dispose(self):
        """Compatibility no-op: only app.db owns shared pool disposal."""


_database_manager: DatabaseManager | None = None


def get_database_manager() -> DatabaseManager:
    """获取数据库管理器单例"""
    global _database_manager
    if _database_manager is None:
        _database_manager = DatabaseManager()
    return _database_manager


def init_database_manager(database_url: str) -> DatabaseManager:
    """初始化数据库管理器"""
    global _database_manager
    _database_manager = DatabaseManager(database_url)
    return _database_manager
