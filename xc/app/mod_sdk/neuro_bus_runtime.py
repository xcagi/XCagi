"""里程碑 S：NeuroBus 生命周期与发布经 Mod 运行时 bundle 解析。"""

from __future__ import annotations

import logging
import threading
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, cast

from app.mod_sdk.neuro_bus_compat import NEURO_BUS_BRIDGE_MOD_ID, is_neuro_bus_via_mod_enabled
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)
_PROVIDER_IMPORT_LOCK = threading.RLock()


# Bound by the committed applicant receipt only. Untrusted event payloads cannot
# choose an event identity or cause an unrelated observation to be deduplicated.
_approval_creation: ContextVar[tuple[str, str] | None] = ContextVar(
    "committed_approval_creation", default=None
)


def is_neuro_bus_runtime_via_mod_enabled() -> bool:
    return is_neuro_bus_via_mod_enabled()


@lru_cache(maxsize=4)
def _load_runtime_providers(mod_path: str, mod_id: str):
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    # The dynamic importer registers the module before executing it. Serialise
    # first-load cache misses so another thread cannot observe that partial module.
    with _PROVIDER_IMPORT_LOCK:
        return import_mod_backend_py(mod_path, mod_id, "bus_runtime_providers")


def _resolve_mod_path() -> tuple[str, str] | tuple[None, None]:
    try:
        from app.mod_sdk.neuro_bus_compat import _resolve_mod_dir

        mod_dir = _resolve_mod_dir()
        if mod_dir:
            return NEURO_BUS_BRIDGE_MOD_ID, str(mod_dir)
    except RECOVERABLE_ERRORS:
        logger.debug("neuro bus runtime mod path failed", exc_info=True)
    return None, None


def _get_bundle() -> dict[str, Any]:
    mod_id, mod_path = _resolve_mod_path()
    if not mod_path:
        raise RuntimeError("neuro bus runtime mod not installed")
    with _PROVIDER_IMPORT_LOCK:
        mod = _load_runtime_providers(mod_path, mod_id or NEURO_BUS_BRIDGE_MOD_ID)
        return cast("dict[str, Any]", mod.create_bus_runtime_bundle())


async def run_lifespan_setup() -> None:
    if not is_neuro_bus_runtime_via_mod_enabled():
        from app.neuro_bus.bus_setup import setup_neuro_bus
        from app.neuro_bus.domains.domains_base import get_domain_registry

        await setup_neuro_bus()
        await get_domain_registry().initialize_all()
        return
    bundle = _get_bundle()
    await bundle["setup"]()


async def run_lifespan_teardown() -> None:
    if not is_neuro_bus_runtime_via_mod_enabled():
        from app.neuro_bus.bus_setup import teardown_neuro_bus
        from app.neuro_bus.domains.domains_base import get_domain_registry

        try:
            await get_domain_registry().shutdown_all()
        finally:
            await teardown_neuro_bus()
        return
    bundle = _get_bundle()
    await bundle["teardown"]()


def publish_host_neuro_event(event_type: str, payload: dict[str, Any], domain: str) -> bool:
    """The single host/bridge publishing implementation; never resolve a Mod here."""
    from app.neuro_bus.bus import get_neuro_bus
    from app.neuro_bus.events.events_base import EventMetadata, EventPriority, NeuroEvent

    bus = get_neuro_bus()
    if not bus.is_running:
        return False
    # Only known observation contracts supply a scoped persisted identity.
    # Other events retain their own root; no payload field grants authority.
    request_id = payload.get("request_id")
    correlation_id = (
        request_id
        if (event_type, domain)
        in {
            ("application.chat.received", "ai_service"),
            ("application.chat.completed", "ai_service"),
            ("application.approval.changed", "safety"),
        }
        and isinstance(request_id, str)
        and len(request_id) == 64
        and all(char in "0123456789abcdef" for char in request_id)
        else None
    )
    metadata = EventMetadata(correlation_id=correlation_id) if correlation_id else None
    preserve = False
    creation = _approval_creation.get()
    stable_approval = (
        creation is not None
        and correlation_id == creation[0]
        and (event_type, domain, payload.get("action"))
        == ("application.approval.changed", "safety", "created")
    )
    if stable_approval and creation is not None:
        metadata = EventMetadata(
            event_id=creation[1], correlation_id=correlation_id, dedup_key=creation[1]
        )
        preserve = True
    if event_type == "shipment.created" and domain == "shipment":
        from app.infrastructure.persistence.shipment_creation_receipt import (
            SHIPMENT_EVENT_ID,
            issued_shipment_event,
        )

        original = payload.get(SHIPMENT_EVENT_ID)
        if original is not None:
            if not issued_shipment_event(original, payload):
                return False
            metadata = EventMetadata(event_id=original, correlation_id=original)
            preserve = True
    ev = NeuroEvent(
        event_type=event_type,
        payload=payload,
        priority=EventPriority.NORMAL,
        metadata=metadata,
        preserve_queue_identity=preserve,
    )
    ev.with_domain(domain)
    if stable_approval:
        return bool(bus.publish(ev, _preserve_queue_identity=True))
    return bool(bus.publish(ev))


def publish_neuro_event_runtime(
    event_type: str, payload: dict[str, Any], domain: str = "global"
) -> bool:
    if not is_neuro_bus_runtime_via_mod_enabled():
        return publish_host_neuro_event(event_type, payload, domain)
    bundle = _get_bundle()
    return bool(bundle["publish"](event_type, payload, domain))


def get_neuro_bus_health_runtime() -> dict[str, Any]:
    if not is_neuro_bus_runtime_via_mod_enabled():
        from app.neuro_bus.bus_setup import get_neuro_bus_manager

        manager = get_neuro_bus_manager()
        return manager.get_health() if manager else {}
    bundle = _get_bundle()
    return cast("dict[str, Any]", bundle["health"]())


__all__ = [
    "is_neuro_bus_runtime_via_mod_enabled",
    "run_lifespan_setup",
    "run_lifespan_teardown",
    "publish_neuro_event_runtime",
    "get_neuro_bus_health_runtime",
]
