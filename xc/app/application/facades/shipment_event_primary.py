"""
Event-primary facade: mutating shipment operations go through NeuroBus commands + handlers.
Read/query methods delegate to the core application service via __getattr__.
"""

from __future__ import annotations

import inspect
import logging
import uuid
from typing import Any, cast

from app.application.shipment_app_service import ShipmentApplicationService
from app.contexts.flags import is_event_primary_enabled
from app.neuro_async_bridge import get_neuro_main_loop, run_coroutine_on_neuro_loop
from app.neuro_bus.bus import get_neuro_bus
from app.neuro_bus.command_gateway import get_command_gateway
from app.neuro_bus.events.events_base import EventPriority, NeuroEvent
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _neuro_runtime_ready() -> bool:
    """Check that the configured loop and its consumer are accepting commands."""
    loop = get_neuro_main_loop()
    if loop is None or not loop.is_running():
        return False
    try:
        return bool(get_neuro_bus().is_running)
    except RECOVERABLE_ERRORS:
        return False


class ShipmentApplicationServiceEventPrimary:
    def __init__(self, core: ShipmentApplicationService) -> None:
        self._core = core

    def __getattr__(self, name: str):
        return getattr(self._core, name)

    def _submit(self, event_type: str, payload: dict) -> dict[str, Any]:
        if not _neuro_runtime_ready():
            return {"success": False, "message": "NeuroBus 未运行或无法入队"}
        return cast(dict[str, Any], self._run_cmd(self._dispatch_command(event_type, payload)))

    async def _dispatch_command(
        self, event_type: str, payload: dict, timeout: float = 120.0
    ) -> Any:
        gw = get_command_gateway()
        bus = get_neuro_bus()
        evt = NeuroEvent(event_type=event_type, payload=dict(payload), priority=EventPriority.HIGH)
        rid = gw.prepare_command_event(evt)
        try:
            if event_type == "shipment.created":
                from sqlalchemy.exc import SQLAlchemyError

                from app.infrastructure.persistence.shipment_creation_receipt import (
                    admit_shipment_creation,
                )

                try:
                    admit_shipment_creation(evt.metadata.event_id, evt.payload)
                except (ValueError, SQLAlchemyError) as exc:
                    return {
                        "success": False,
                        "reconciliation_required": True,
                        "message": str(exc) if isinstance(exc, ValueError) else "发货签发未确认",
                    }
            if not bus.publish(evt):
                return {
                    "success": False,
                    "message": "NeuroBus 未运行或无法入队",
                    "event_id": evt.metadata.event_id,
                }
            return await gw.wait_for_result(rid, timeout=timeout)
        except TimeoutError:
            return {
                "success": False,
                "message": "发货操作超时",
                "event_id": evt.metadata.event_id,
                "reconciliation_required": True,
            }
        finally:
            gw.cancel_pending(rid)

    def _run_cmd(self, coro):
        try:
            return run_coroutine_on_neuro_loop(coro, timeout=120.0)
        except RECOVERABLE_ERRORS as e:
            logger.exception("event-primary shipment command failed: %s", e)
            return {"success": False, "message": str(e)}
        finally:
            if (
                inspect.iscoroutine(coro)
                and inspect.getcoroutinestate(coro) == inspect.CORO_CREATED
            ):
                coro.close()

    def create_shipment(
        self,
        unit_name: str,
        items_data: list[dict[str, Any]],
        contact_person: str = "",
        contact_phone: str = "",
        external_order_number: str = "",
        order_date: str = "",
        source_fingerprint: str = "",
        source_kind: str = "",
    ) -> dict[str, Any]:
        if not is_event_primary_enabled("shipment"):
            return self._core.create_shipment(
                unit_name,
                items_data,
                contact_person,
                contact_phone,
                external_order_number=external_order_number,
                order_date=order_date,
                source_fingerprint=source_fingerprint,
                source_kind=source_kind,
            )
        payload = {
            "shipment_id": f"PENDING-{uuid.uuid4().hex[:12]}",
            "unit_name": unit_name,
            "items": items_data,
            "contact_person": contact_person,
            "contact_phone": contact_phone,
            "deduct_inventory": True,
            "external_order_number": external_order_number,
            "order_date": order_date,
            "source_fingerprint": source_fingerprint,
            "source_kind": source_kind,
        }
        return self._submit("shipment.created", payload)

    def cancel_shipment(self, shipment_id: int) -> dict[str, Any]:
        if not is_event_primary_enabled("shipment"):
            return self._core.cancel_shipment(shipment_id)
        return self._submit(
            "shipment.cancelled",
            {"shipment_id": shipment_id, "reason": "user", "restore_inventory": True},
        )

    def delete_shipment(self, shipment_id: int) -> dict[str, Any]:
        if not is_event_primary_enabled("shipment"):
            return self._core.delete_shipment(shipment_id)
        return self._submit("shipment.deleted", {"shipment_id": shipment_id})

    def mark_as_printed(self, shipment_id: int, printer_name: str = "") -> dict[str, Any]:
        if not is_event_primary_enabled("shipment"):
            return self._core.mark_as_printed(shipment_id, printer_name)
        return self._submit(
            "shipment.printed",
            {"shipment_id": shipment_id, "printer_name": printer_name, "generate_record": True},
        )
