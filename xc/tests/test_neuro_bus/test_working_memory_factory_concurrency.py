"""Deterministic thread interleavings at the working-memory factory boundary."""

from __future__ import annotations

import inspect
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.domain.neuro.cognition.working_memory import (
    get_working_memory,
    reset_working_memory,
)


@pytest.fixture(autouse=True)
def reset():
    reset_working_memory()
    yield
    reset_working_memory()


class TestWorkingMemory:
    @pytest.mark.parametrize("warm_cache", [False, True])
    @pytest.mark.parametrize("replace_slot", [False, True])
    def test_factory_keeps_checked_object_during_concurrent_slot_change(
        self, warm_cache, replace_slot
    ):
        if warm_cache:
            get_working_memory("session-a", "user-a", False)

        lines, first_line = inspect.getsourcelines(get_working_memory)
        return_line = first_line + next(
            index for index, line in enumerate(lines) if line.strip().startswith("return ")
        )
        paused, resume = Event(), Event()

        def trace(frame, event, arg):
            if (
                event == "line"
                and frame.f_code is get_working_memory.__code__
                and frame.f_lineno == return_line
            ):
                paused.set()
                if not resume.wait(timeout=5):
                    raise TimeoutError("factory did not resume")
            return trace

        def read_first():
            previous = sys.gettrace()
            sys.settrace(trace)
            try:
                return get_working_memory("session-a", "user-a", False)
            finally:
                sys.settrace(previous)

        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(read_first)
            try:
                assert paused.wait(timeout=5), "factory did not reach its return"
                if replace_slot:
                    second = get_working_memory("session-b", "user-b", True)
                    assert (second._session_id, second._user_id, second._enable_long_term) == (
                        "session-b", "user-b", True
                    )
                else:
                    reset_working_memory()
            finally:
                resume.set()
            result = first.result(timeout=5)

        assert (result._session_id, result._user_id, result._enable_long_term) == (
            "session-a", "user-a", False
        )
        if replace_slot:
            assert get_working_memory("session-b", "user-b", True) is second

    def test_factory_preserves_sequential_key_reuse_and_reset(self):
        first = get_working_memory("session-a", "user-a", False)
        assert get_working_memory("session-a", "user-a", False) is first
        long_term = get_working_memory("session-a", "user-a", True)
        assert long_term is not first
        another_user = get_working_memory("session-a", "user-b", True)
        assert another_user is not long_term
        another_session = get_working_memory("session-b", "user-b", True)
        assert another_session is not another_user
        reset_working_memory()
        assert get_working_memory("session-b", "user-b", True) is not another_session
