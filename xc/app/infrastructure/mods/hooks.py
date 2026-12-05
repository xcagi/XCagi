"""
Mod Hook System - Event subscription and trigger mechanism
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


_registering_mod: ContextVar[str | None] = ContextVar("registering_hook_mod", default=None)


@contextmanager
def registering_mod_hooks(mod_id: str) -> Iterator[None]:
    token = _registering_mod.set(mod_id)
    initialized = False
    try:
        yield
        initialized = True
    finally:
        _registering_mod.reset(token)
        if not initialized:
            get_hook_manager().unsubscribe_mod(mod_id)


def _handler_name(handler: Callable) -> str:
    return getattr(handler, "__name__", type(handler).__name__)


class HookManager:
    _instance = None

    def __init__(self):
        self._subscribers: dict[str, dict[object, tuple[str | None, Callable]]] = {}
        self._lock = RLock()

    @classmethod
    def get_instance(cls) -> "HookManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def subscribe(self, event: str, handler: Callable, *, mod_id: str | None = None) -> None:
        with self._lock:
            subscribers = self._subscribers.setdefault(event, {})
            mod_id = mod_id or _registering_mod.get()
            entry = (mod_id, handler)
            if mod_id is None or entry not in subscribers.values():
                subscribers[object()] = entry

    def unsubscribe(self, event: str, handler: Callable) -> None:
        with self._lock:
            subscribers = self._subscribers.get(event, {})
            for registration, (_, callback) in subscribers.items():
                if callback == handler:
                    del subscribers[registration]
                    break

    def unsubscribe_mod(self, mod_id: str) -> None:
        with self._lock:
            for event, entries in list(self._subscribers.items()):
                remaining = {
                    registration: entry
                    for registration, entry in entries.items()
                    if entry[0] != mod_id
                }
                if remaining:
                    self._subscribers[event] = remaining
                else:
                    del self._subscribers[event]

    def trigger(self, event: str, *args, **kwargs) -> None:
        with self._lock:
            registrations = tuple(self._subscribers.get(event, ()))
        for registration in registrations:
            # Claim this exact registration before releasing the lock to invoke user code.
            # A reinstalled handler receives a fresh registration and waits for the next event.
            with self._lock:
                entry = self._subscribers.get(event, {}).get(registration)
            if entry is None:
                continue
            _, handler = entry
            try:
                handler(*args, **kwargs)
            except RECOVERABLE_ERRORS as e:
                logger.error("Hook handler failed: %s -> %s: %s", event, _handler_name(handler), e)

    def list_subscribers(self, event: str) -> list[str]:
        with self._lock:
            entries = self._subscribers.get(event, {})
            return [_handler_name(handler) for _, handler in entries.values()]


def get_hook_manager() -> HookManager:
    return HookManager.get_instance()


def subscribe(event: str, handler: Callable, *, mod_id: str | None = None) -> None:
    get_hook_manager().subscribe(event, handler, mod_id=mod_id)


def trigger(event: str, *args, **kwargs) -> None:
    # 检查前端是否启用了原版模式，如果是则跳过所有 hooks
    try:
        from app.fastapi_routes.state import read_client_mods_off_state

        if read_client_mods_off_state():
            logger.debug("Hook skipped (client_mods_off=True): %s", event)
            return
    except RECOVERABLE_ERRORS:
        pass

    get_hook_manager().trigger(event, *args, **kwargs)
