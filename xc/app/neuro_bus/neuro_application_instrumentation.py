"""Application 服务观测及两层共用的调用包装。"""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

from app.neuro_bus.application_neuro_bridge import neuro_trace_app_service_call
from app.utils.operational_errors import RECOVERABLE_ERRORS

_app_scope: ContextVar[tuple[int, bool]] = ContextVar("neuro_app_scope", default=(0, False))


def _enter_sample_scope(scope: ContextVar[tuple[int, bool]]) -> bool:
    """Share a sampling decision only within the current logical call context."""
    depth, emit = scope.get()
    if depth == 0:
        try:
            from app.neuro_bus.neuro_trace_config import should_sample_app_service

            emit = should_sample_app_service()
        except RECOVERABLE_ERRORS:
            emit = True
    scope.set((depth + 1, emit))
    return emit


def _exit_sample_scope(scope: ContextVar[tuple[int, bool]]) -> None:
    depth, emit = scope.get()
    scope.set((depth - 1, emit) if depth > 1 else (0, False))


def _app_enter() -> bool:
    return _enter_sample_scope(_app_scope)


def _app_exit() -> None:
    _exit_sample_scope(_app_scope)


def _wrap_sampled_trace(
    label: str,
    method: str,
    fn: Callable[..., Any],
    enter: Callable[[], bool],
    leave: Callable[[], None],
    trace: Callable[..., None],
) -> Callable[..., Any]:
    """One observation per call, not a business identity or execution receipt."""
    if inspect.iscoroutinefunction(fn):

        async def awrapped(*args: Any, **kwargs: Any) -> Any:
            emit = enter()
            try:
                t0 = time.perf_counter()
                extra = {"observation_id": uuid4().hex} if emit else {}
                if emit:
                    trace(label, method, "start", extra=extra)
                try:
                    out = await fn(*args, **kwargs)
                except RECOVERABLE_ERRORS as exc:
                    if emit:
                        trace(
                            label, method, "error",
                            duration_ms=(time.perf_counter() - t0) * 1000.0,
                            error=str(exc), extra=extra,
                        )
                    raise
                if emit:
                    trace(
                        label, method, "end",
                        duration_ms=(time.perf_counter() - t0) * 1000.0,
                        extra=extra,
                    )
                return out
            finally:
                leave()

        return awrapped

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        emit = enter()
        try:
            t0 = time.perf_counter()
            extra = {"observation_id": uuid4().hex} if emit else {}
            if emit:
                trace(label, method, "start", extra=extra)
            try:
                out = fn(*args, **kwargs)
            except RECOVERABLE_ERRORS as exc:
                if emit:
                    trace(
                        label, method, "error",
                        duration_ms=(time.perf_counter() - t0) * 1000.0,
                        error=str(exc), extra=extra,
                    )
                raise
            if emit:
                trace(
                    label, method, "end",
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    extra=extra,
                )
            return out
        finally:
            leave()

    return wrapped


def _wrap_function(
    service_label: str, method_name: str, fn: Callable[..., Any]
) -> Callable[..., Any]:
    return _wrap_sampled_trace(
        service_label, method_name, fn,
        lambda: _app_enter(),
        lambda: _app_exit(),
        lambda *args, **kwargs: neuro_trace_app_service_call(*args, **kwargs),
    )


_SKIP_NAMES = frozenset({"__init__", "__new__", "__del__", "__repr__", "__str__"})


def instrument_application_service_class(
    cls: type[Any],
    service_name: str | None = None,
) -> type[Any]:
    label = service_name or cls.__name__
    for name, member in list(cls.__dict__.items()):
        if name.startswith("_") or name in _SKIP_NAMES:
            continue
        if isinstance(member, (classmethod, staticmethod, property)):
            continue
        if not callable(member):
            continue
        setattr(cls, name, _wrap_function(label, name, member))
    return cls


def instrument_approval_service_class(cls: type[Any]) -> type[Any]:
    """workflow.ApprovalService 等非 *ApplicationService 命名。"""
    return instrument_application_service_class(cls, service_name=cls.__name__)
