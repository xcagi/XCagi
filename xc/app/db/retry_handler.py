"""
SQLite Database Retry Handler

Provides retry logic for SQLite database operations to handle "database is locked" errors
that occur under concurrent write scenarios.
"""

import functools
import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS, is_database_lock_error

logger = logging.getLogger(__name__)

_sqlite_retry_errors: tuple[type[Exception], ...] = ()
try:
    import sqlite3

    _sqlite_retry_errors = (sqlite3.OperationalError,)
except ImportError:
    pass

_RETRYABLE_DB_ERRORS: tuple[type[Exception], ...] = RECOVERABLE_ERRORS + _sqlite_retry_errors

T = TypeVar("T")

# Default retry configuration
DEFAULT_RETRY_ATTEMPTS = 3
DEFAULT_RETRY_DELAY = 0.5  # seconds
DEFAULT_RETRY_BACKOFF = 2.0  # exponential backoff multiplier


def is_database_locked_error(error: Exception) -> bool:
    """Compatibility entry for the shared, evidence-based SQLite classifier."""
    return is_database_lock_error(error)


def with_sqlite_retry(
    max_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    base_delay: float = DEFAULT_RETRY_DELAY,
    backoff: float = DEFAULT_RETRY_BACKOFF,
    on_retry: Callable[[Exception, int], None] | None = None,
    reraise_original: bool = False,
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """
    Decorator for SQLite database operations with automatic retry on lock errors.

    This addresses the SQLite concurrency issue where concurrent writes cause
    "database is locked" errors. The retry logic uses exponential backoff.

    Args:
        max_attempts: Maximum number of retry attempts (default: 3)
        base_delay: Initial delay between retries in seconds (default: 0.5)
        backoff: Exponential backoff multiplier (default: 2.0)
        on_retry: Optional callback function called on each retry with (error, attempt_number)
        reraise_original: If True, re-raise the original error instead of wrapping it

    Returns:
        Decorated function with retry logic

    Usage:
        @with_sqlite_retry(max_attempts=3, base_delay=0.5)
        def create_shipment_record(session_factory, data):
            with session_factory.begin() as db:
                record = ShipmentRecord(**data)
                db.add(record)
                db.flush()
                return record.id

    Each attempt must own and release its transaction. Only use this decorator
    for replay-safe database operations, not external effects or an open session.
    """

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exception: Exception | None = None
            delay = base_delay

            if max_attempts < 1:
                return func(*args, **kwargs)

            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except _RETRYABLE_DB_ERRORS as e:
                    last_exception = e

                    # Check if this is a retryable database lock error
                    if not is_database_locked_error(e):
                        # Not a lock error, re-raise immediately
                        raise

                    # Database locked - retry with backoff
                    if attempt < max_attempts:
                        logger.warning(
                            "Database locked in %s (attempt %d/%d): %s. Retrying in %.2fs...",
                            func.__name__,
                            attempt,
                            max_attempts,
                            e,
                            delay,
                        )

                        if on_retry:
                            try:
                                on_retry(e, attempt)
                            except BOUNDARY_ERRORS:
                                logger.warning("SQLite retry callback failed", exc_info=True)

                        time.sleep(delay)
                        delay *= backoff
                    else:
                        # Final attempt failed
                        logger.error(
                            "Database locked in %s after %d attempts: %s",
                            func.__name__,
                            max_attempts,
                            e,
                        )

                        if reraise_original:
                            raise

                        # Wrap the error with context
                        raise RuntimeError(
                            f"Database is locked after {max_attempts} retry attempts. "
                            f"Original error: {e}"
                        ) from e

            # Should not reach here, but just in case
            if last_exception:
                if reraise_original:
                    raise last_exception
                raise RuntimeError("Unexpected retry loop exit") from last_exception

            raise RuntimeError("Unexpected retry loop exit")

        return wrapper

    return decorator


def execute_with_retry(
    operation: Callable[..., T],
    *args: Any,
    max_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    base_delay: float = DEFAULT_RETRY_DELAY,
    backoff: float = DEFAULT_RETRY_BACKOFF,
    **kwargs: Any,
) -> T:
    """
    Execute a database operation with retry logic.

    This is the non-decorator version for dynamic retry logic.

    Args:
        operation: The function to execute
        *args: Positional arguments for the operation
        max_attempts: Maximum retry attempts
        base_delay: Initial retry delay
        backoff: Exponential backoff multiplier
        **kwargs: Keyword arguments for the operation

    Returns:
        Result of the operation

    Raises:
        RuntimeError: If all retry attempts fail

    Only replay operations that own and clean up their transaction on every attempt.
    Never pass an existing SQLAlchemy Session.commit or an external side effect.
    """
    # Match with_sqlite_retry: a non-positive limit disables retry, not execution.
    if max_attempts < 1:
        return operation(*args, **kwargs)

    delay = base_delay

    for attempt in range(1, max_attempts + 1):
        try:
            return operation(*args, **kwargs)
        except _RETRYABLE_DB_ERRORS as e:
            if not is_database_locked_error(e):
                raise

            if attempt < max_attempts:
                logger.warning(
                    "Database locked (attempt %d/%d): %s. Retrying in %.2fs...",
                    attempt,
                    max_attempts,
                    e,
                    delay,
                )
                time.sleep(delay)
                delay *= backoff
            else:
                logger.error("Database locked after %d attempts: %s", max_attempts, e)
                raise RuntimeError(
                    f"Database is locked after {max_attempts} retry attempts: {e}"
                ) from e

    raise RuntimeError("Unexpected retry loop exit")


# Compatibility entry for callers that own the transaction boundary.


def safe_commit(session, max_attempts: int = DEFAULT_RETRY_ATTEMPTS) -> None:
    """Commit once; the transaction owner must roll back on failure.

    A failed SQLAlchemy flush can leave the session inactive. Retrying commit
    on that same session cannot replay the transaction and may obscure the
    original database error. A post-commit failure can also be ambiguous.
    The legacy max_attempts argument is retained for API compatibility only.
    """
    session.commit()
