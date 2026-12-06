"""Tests for app.db.retry_handler — coverage ramp C3.2-a.

Covers:
* ``is_database_locked_error`` recognition (str / type / mixed).
* ``with_sqlite_retry`` decorator: success path, lock retry, non-lock re-raise,
  exhaustion, ``on_retry`` callback (incl. callback that raises), and
  ``reraise_original=True`` flag.
* ``execute_with_retry`` function: same paths, dynamic invocation.
* ``safe_commit`` happy path.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Mapped

from app.db.retry_handler import (
    execute_with_retry,
    is_database_locked_error,
    safe_commit,
    with_sqlite_retry,
)


class TestIsDatabaseLockedError:
    """String and exception-type recognition."""

    def test_message_database_is_locked(self) -> None:
        err = sqlite3.OperationalError("database is locked")
        assert is_database_locked_error(err) is True

    def test_untyped_message_does_not_authorize_database_retry(self) -> None:
        err = RuntimeError("database locked for write")
        assert is_database_locked_error(err) is False

    def test_operationalerror_type_is_not_proof_of_lock_contention(self) -> None:
        err = sqlite3.OperationalError("some unrelated message")
        assert is_database_locked_error(err) is False

    def test_unrelated_error_returns_false(self) -> None:
        err = ValueError("not a db error")
        assert is_database_locked_error(err) is False

    def test_indicator_in_message(self) -> None:
        err = RuntimeError("connection locked by another tx")
        assert is_database_locked_error(err) is False

    def test_str_with_locked_keyword(self) -> None:
        err = RuntimeError("table is locked")
        assert is_database_locked_error(err) is False


class TestWithSqliteRetry:
    """``with_sqlite_retry`` decorator behavior."""

    def test_success_first_attempt_does_not_sleep(self) -> None:
        sleep_calls: list[float] = []

        def fake_sleep(s: float) -> None:
            sleep_calls.append(s)

        @with_sqlite_retry(max_attempts=3, base_delay=0.5, backoff=2.0)
        def good_op() -> str:
            return "ok"

        with patch("app.db.retry_handler.time.sleep", side_effect=fake_sleep):
            assert good_op() == "ok"
        assert sleep_calls == []

    def test_locked_error_retries_with_exponential_backoff(self) -> None:
        sleep_calls: list[float] = []
        attempts: list[int] = []

        def fake_sleep(s: float) -> None:
            sleep_calls.append(s)

        @with_sqlite_retry(max_attempts=3, base_delay=0.5, backoff=2.0)
        def flaky_op() -> str:
            attempts.append(1)
            if len(attempts) < 3:
                raise sqlite3.OperationalError("database is locked")
            return "recovered"

        with patch("app.db.retry_handler.time.sleep", side_effect=fake_sleep):
            assert flaky_op() == "recovered"

        assert len(attempts) == 3
        # First retry: 0.5, second retry: 1.0 (0.5 * 2.0)
        assert sleep_calls == [0.5, 1.0]

    def test_non_lock_error_reraises_immediately(self) -> None:
        attempts: list[int] = []

        @with_sqlite_retry(max_attempts=3, base_delay=0.5, backoff=2.0)
        def bad_op() -> str:
            attempts.append(1)
            raise ValueError("not a lock error")

        with patch("app.db.retry_handler.time.sleep") as mock_sleep:
            with pytest.raises(ValueError, match="not a lock error"):
                bad_op()
        assert len(attempts) == 1
        mock_sleep.assert_not_called()

    def test_exhausted_retries_raises_runtime_error(self) -> None:
        @with_sqlite_retry(max_attempts=2, base_delay=0.1, backoff=2.0)
        def always_locked() -> str:
            raise sqlite3.OperationalError("database is locked")

        with patch("app.db.retry_handler.time.sleep"):
            with pytest.raises(RuntimeError, match="Database is locked after 2 retry attempts"):
                always_locked()

    def test_exhausted_with_reraise_original_returns_original_error(self) -> None:
        original = sqlite3.OperationalError("database is locked")

        @with_sqlite_retry(max_attempts=2, base_delay=0.1, reraise_original=True)
        def always_locked() -> str:
            raise original

        with patch("app.db.retry_handler.time.sleep"):
            with pytest.raises(sqlite3.OperationalError):
                always_locked()

    def test_on_retry_callback_invoked_with_error_and_attempt(self) -> None:
        seen: list[tuple[Exception, int]] = []

        @with_sqlite_retry(
            max_attempts=3,
            base_delay=0.01,
            on_retry=lambda err, n: seen.append((err, n)),
        )
        def flaky() -> str:
            if len(seen) < 2:
                raise sqlite3.OperationalError("database is locked")
            return "done"

        with patch("app.db.retry_handler.time.sleep"):
            assert flaky() == "done"
        assert len(seen) == 2
        assert seen[0][1] == 1
        assert seen[1][1] == 2

    def test_on_retry_callback_exception_is_swallowed(self) -> None:
        def broken_cb(err: Exception, attempt: int) -> None:
            raise RuntimeError("callback boom")

        @with_sqlite_retry(
            max_attempts=3,
            base_delay=0.01,
            on_retry=broken_cb,
        )
        def flaky() -> str:
            if not hasattr(flaky, "called"):
                flaky.called = True  # type: ignore[attr-defined]
                raise sqlite3.OperationalError("database is locked")
            return "ok"

        with patch("app.db.retry_handler.time.sleep"):
            assert flaky() == "ok"

    def test_max_attempts_zero_calls_function_once(self) -> None:
        attempts: list[int] = []

        @with_sqlite_retry(max_attempts=0, base_delay=0.5)
        def op() -> str:
            attempts.append(1)
            return "once"

        with patch("app.db.retry_handler.time.sleep"):
            assert op() == "once"
        assert len(attempts) == 1


class TestExecuteWithRetry:
    """Non-decorator entry point."""

    def test_success_returns_value(self) -> None:
        op = MagicMock(return_value=42)
        with patch("app.db.retry_handler.time.sleep"):
            assert execute_with_retry(op, max_attempts=3) == 42
        op.assert_called_once()

    def test_locked_retries_with_backoff(self) -> None:
        sleeps: list[float] = []
        op = MagicMock(side_effect=[sqlite3.OperationalError("database is locked"), "ok"])
        with patch("app.db.retry_handler.time.sleep", side_effect=lambda s: sleeps.append(s)):
            assert execute_with_retry(op, max_attempts=3, base_delay=0.5, backoff=2.0) == "ok"
        assert sleeps == [0.5]

    def test_non_lock_reraises(self) -> None:
        op = MagicMock(side_effect=ValueError("nope"))
        with patch("app.db.retry_handler.time.sleep") as mock_sleep:
            with pytest.raises(ValueError):
                execute_with_retry(op)
        mock_sleep.assert_not_called()

    def test_exhausted_raises_runtime(self) -> None:
        op = MagicMock(side_effect=sqlite3.OperationalError("database is locked"))
        with patch("app.db.retry_handler.time.sleep"):
            with pytest.raises(RuntimeError, match="Database is locked after 1 retry attempts"):
                execute_with_retry(op, max_attempts=1)


class TestSafeCommit:
    """Commit once without replaying a potentially invalid transaction."""

    def test_commit_success(self) -> None:
        session = MagicMock()
        session.commit.return_value = None
        with patch("app.db.retry_handler.time.sleep"):
            safe_commit(session, max_attempts=3)
        session.commit.assert_called_once_with()

    def test_commit_lock_preserves_original_without_replaying(self) -> None:
        session = MagicMock()
        original = sqlite3.OperationalError("database is locked")
        session.commit.side_effect = [original, None]
        with patch("app.db.retry_handler.time.sleep") as sleep, pytest.raises(
            sqlite3.OperationalError
        ) as caught:
            safe_commit(session, max_attempts=3)
        assert caught.value is original
        session.commit.assert_called_once_with()
        sleep.assert_not_called()


@pytest.mark.parametrize("wrapper", [with_sqlite_retry, execute_with_retry])
@pytest.mark.parametrize("statement", ["select * from missing_table", "invalid sql locked"])
def test_real_sqlite_schema_errors_are_not_retried(wrapper, statement):
    attempts = []
    with sqlite3.connect(":memory:") as database:

        def operation():
            attempts.append(True)
            return database.execute(statement)

        with patch("app.db.retry_handler.time.sleep") as sleep:
            with pytest.raises(sqlite3.OperationalError):
                if wrapper is with_sqlite_retry:
                    wrapper()(operation)()
                else:
                    wrapper(operation)
        assert attempts == [True]
        sleep.assert_not_called()


def test_real_sqlite_lock_and_sqlalchemy_original_are_recognized(tmp_path):
    from sqlalchemy.exc import OperationalError

    path = tmp_path / "contention.sqlite"
    with sqlite3.connect(path) as owner, sqlite3.connect(path, timeout=0) as contender:
        owner.execute("create table data(value integer)")
        owner.execute("insert into data values (1)")
        with pytest.raises(sqlite3.OperationalError) as caught:
            contender.execute("insert into data values (2)")
        assert is_database_locked_error(caught.value)
        wrapped = OperationalError("insert into data values (?)", (2,), caught.value)
        assert is_database_locked_error(wrapped)


@pytest.mark.parametrize("max_attempts", [0, -1])
def test_disabled_retry_still_invokes_operation_once(max_attempts):
    op = MagicMock(return_value=42)
    with patch("app.db.retry_handler.time.sleep") as sleep:
        assert execute_with_retry(op, "arg", max_attempts=max_attempts, flag=True) == 42
    op.assert_called_once_with("arg", flag=True)
    sleep.assert_not_called()


@pytest.mark.parametrize("max_attempts", [0, -1])
def test_disabled_retry_preserves_original_lock_error(max_attempts):
    error = sqlite3.OperationalError("database is locked")
    op = MagicMock(side_effect=error)
    with patch("app.db.retry_handler.time.sleep") as sleep, pytest.raises(
        sqlite3.OperationalError
    ) as caught:
        execute_with_retry(op, max_attempts=max_attempts)
    assert caught.value is error
    op.assert_called_once_with()
    sleep.assert_not_called()


@pytest.mark.parametrize("max_attempts", [0, -1])
def test_disabled_retry_safe_commit_still_commits(max_attempts):
    session = MagicMock()
    with patch("app.db.retry_handler.time.sleep") as sleep:
        safe_commit(session, max_attempts=max_attempts)
    session.commit.assert_called_once_with()
    sleep.assert_not_called()


@pytest.mark.parametrize("state", ["40P01", "40001", "55P03", "08006", "23505", "57014"])
@pytest.mark.parametrize("attribute", ["sqlstate", "pgcode"])
def test_transaction_conflict_uses_driver_sqlstate(state, attribute):
    from sqlalchemy.exc import OperationalError

    from app.utils.operational_errors import is_database_transaction_conflict

    original = Exception("opaque driver error")
    setattr(original, attribute, state)
    wrapped = OperationalError(None, None, original)
    assert is_database_transaction_conflict(wrapped) == (state in {"40P01", "40001", "55P03"})
    invalidated = OperationalError(None, None, original, connection_invalidated=True)
    assert not is_database_transaction_conflict(invalidated)
    assert not is_database_transaction_conflict(RuntimeError(state))


def test_safe_commit_real_failed_flush_requires_new_transaction(tmp_path):
    from sqlalchemy import create_engine, select
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import DeclarativeBase, Session, mapped_column

    from app.utils.operational_errors import is_database_transaction_conflict

    class Base(DeclarativeBase):
        pass

    class Item(Base):
        __tablename__ = "items"
        id: Mapped[int] = mapped_column(primary_key=True)

    engine = create_engine(f"sqlite:///{tmp_path / 'locked.sqlite'}", connect_args={"timeout": 0})
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as owner, Session(engine) as contender:
            owner.add(Item(id=1))
            owner.flush()
            contender.add(Item(id=2))
            with patch.object(contender, "commit", wraps=contender.commit) as commit, pytest.raises(
                OperationalError
            ) as caught:
                safe_commit(contender, max_attempts=3)
            assert commit.call_count == 1
            assert is_database_transaction_conflict(caught.value)
            assert not contender.is_active
            contender.rollback()
            owner.commit()
            contender.add(Item(id=2))
            safe_commit(contender)
        with Session(engine) as check:
            assert check.scalars(select(Item.id).order_by(Item.id)).all() == [1, 2]
    finally:
        engine.dispose()
