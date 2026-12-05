"""Finance/report/AI handlers must enter the startup registration chain."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.neuro_bus.register_all_domains_complete import register_domain_handlers_only


@pytest.mark.asyncio
async def test_register_domain_handlers_calls_finance_report_and_ai():
    mock_bus = MagicMock()
    finance = MagicMock()
    report = MagicMock()
    ai_domain = MagicMock()

    with (
        patch(
            "app.neuro_bus.domains.finance_domain_handlers.register_finance_domain_handlers",
            finance,
        ),
        patch(
            "app.neuro_bus.domains.report_domain_handlers.register_report_domain_handlers",
            report,
        ),
        patch(
            "app.neuro_bus.domains.ai_service_domain.get_ai_service_domain",
            return_value=ai_domain,
        ) as get_ai,
        patch(
            "app.neuro_bus.domains.product_domain_handlers.register_product_domain_handlers",
            MagicMock(),
        ),
        patch(
            "app.neuro_bus.domains.shipment_domain_handlers.register_shipment_domain_handlers",
            MagicMock(),
        ),
        patch(
            "app.neuro_bus.domains.application_event_consumers.register_application_event_consumers",
            MagicMock(),
        ),
    ):
        await register_domain_handlers_only(mock_bus)

    finance.assert_called_once_with(mock_bus)
    report.assert_called_once_with(mock_bus)
    get_ai.assert_called_once()


@pytest.mark.asyncio
async def test_domain_registration_and_followups_stay_on_the_supplied_bus(monkeypatch):
    from app.mod_sdk.neuro_bus_handler_registry import register_domain_handlers_for_runtime
    from app.neuro_bus import bus as bus_module
    from app.neuro_bus.domains import inventory_domain_handlers, report_domain_handlers
    from app.neuro_bus.events.events_base import NeuroEvent

    default, first, second = (bus_module.NeuroBus() for _ in range(3))
    monkeypatch.setattr(bus_module, "_neuro_bus", default)
    monkeypatch.setattr(
        report_domain_handlers,
        "generate_monthly_finance_summary",
        lambda tenant, year, month: {"success": True, "summary": {"tenant": tenant}},
    )
    service = MagicMock()
    service.return_value.create_purchase_inbound.return_value = {"success": False}
    monkeypatch.setattr(inventory_domain_handlers, "PurchaseService", service)
    owned_events = (
        "inventory.auto_inbound_requested",
        "ocr.completed",
        "print.job_submitted",
        "finance.approval_requested",
        "finance.approval_completed",
        "report.monthly_summary_requested",
        "product.created",
        "shipment.created",
        "application.products.imported",
    )
    for bus, via_mod in ((first, False), (second, True), (first, True)):
        monkeypatch.setenv("XCAGI_DISABLE_NEURO_BUS_HANDLERS_MOD", "0" if via_mod else "1")
        monkeypatch.setenv("XCAGI_NEURO_BUS_HANDLERS_VIA_MOD", "1")
        result = await register_domain_handlers_for_runtime(bus)
        if via_mod:
            assert result["execution_path"].startswith("mod:") and result["errors"] == []
        else:
            assert result["execution_path"].startswith("host.")
        assert all(len(bus._handlers[event]) == 1 for event in owned_events)
    assert all(not default._handlers.get(event) for event in owned_events)

    removed = first._handlers["report.monthly_summary_requested"][0]
    assert first.unsubscribe(removed)
    await register_domain_handlers_only(first)
    assert not first.has_subscription(removed)
    assert len(first._handlers["report.monthly_summary_requested"]) == 1
    # Exercise the real dispatch and enqueue paths without a worker draining the queues.
    for bus in (default, first, second):
        monkeypatch.setattr(bus, "_running", True)
    for bus, other, tenant in ((first, second, 1), (second, first, 2)):
        for event_type, payload, outgoing in (
            (
                "report.monthly_summary_requested",
                {"tenant_id": tenant},
                "report.monthly_summary_generated",
            ),
            ("ocr.completed", {"doc_type": "invoice"}, "inventory.auto_inbound_requested"),
            ("inventory.auto_inbound_requested", {}, "inventory.inbound_failed"),
            (
                "finance.approval_completed",
                {"decision": "invalid"},
                "finance.approval_completion_failed",
            ),
            ("product.created", {"product_id": "p1"}, "product.cache_invalidated"),
        ):
            incoming = NeuroEvent(event_type=event_type, payload=payload, source="test")
            assert await bus._dispatch_event(incoming) == "handled"
            published = bus._event_queue.get()
            assert published is not None and published.event_type == outgoing
            assert bus._event_queue.get() is None
            assert other._event_queue.get() is None
            assert default._event_queue.get() is None
