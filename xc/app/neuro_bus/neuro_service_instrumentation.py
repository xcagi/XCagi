"""Services 层方法观测；复用 Application 包装与采样规则，保留独立采样域。"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from app.neuro_bus.application_neuro_bridge import neuro_trace_service_call
from app.neuro_bus.neuro_application_instrumentation import (
    _enter_sample_scope,
    _exit_sample_scope,
    _wrap_sampled_trace,
)

_svc_scope: ContextVar[tuple[int, bool]] = ContextVar("neuro_svc_scope", default=(0, False))


def _svc_enter() -> bool:
    return _enter_sample_scope(_svc_scope)


def _svc_exit() -> None:
    _exit_sample_scope(_svc_scope)


def _wrap_fn(module_label: str, method_name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    return _wrap_sampled_trace(
        module_label, method_name, fn,
        lambda: _svc_enter(),
        lambda: _svc_exit(),
        lambda *args, **kwargs: neuro_trace_service_call(*args, **kwargs),
    )


_SKIP = frozenset({"__init__", "__new__", "__del__", "__repr__", "__str__"})


def instrument_service_layer_class(cls: type[Any], module_label: str) -> type[Any]:
    for name, member in list(cls.__dict__.items()):
        if name.startswith("_") or name in _SKIP:
            continue
        if isinstance(member, (classmethod, staticmethod, property)):
            continue
        if not callable(member):
            continue
        setattr(cls, name, _wrap_fn(module_label, name, member))
    return cls
