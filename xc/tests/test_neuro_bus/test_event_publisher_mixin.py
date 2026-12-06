"""neuro_bus event_publisher_mixin 单测。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.neuro_bus.domains import (
    finance_domain_handlers,
    inventory_domain_handlers,
    ocr_domain_handlers,
    report_domain_handlers,
)
from app.neuro_bus.event_publisher_mixin import NeuroEventPublisherMixin
from app.neuro_bus.events.events_base import EventPriority


class _DemoService(NeuroEventPublisherMixin):
    pass


def test_publish_event_returns_event_id():
    bus = MagicMock()
    with patch("app.neuro_bus.event_publisher_mixin.get_neuro_bus", return_value=bus):
        svc = _DemoService()
        event_id = svc._publish_event("demo.created", {"id": 1})
        assert event_id
        bus.publish.assert_called_once()
        event = bus.publish.call_args[0][0]
        assert event.event_type == "demo.created"
        assert event.payload.get("source") == "_DemoService"
        assert event.priority == EventPriority.NORMAL


def test_publish_event_custom_priority():
    bus = MagicMock()
    with patch("app.neuro_bus.event_publisher_mixin.get_neuro_bus", return_value=bus):
        svc = _DemoService()
        svc._publish_event("demo.urgent", {}, priority=EventPriority.CRITICAL)
        event = bus.publish.call_args[0][0]
        assert event.priority == EventPriority.CRITICAL


def test_publish_event_failure_returns_empty():
    with patch(
        "app.neuro_bus.event_publisher_mixin.get_neuro_bus",
        side_effect=ConnectionError("bus down"),
    ):
        svc = _DemoService()
        assert svc._publish_event("demo.fail", {}) == ""


@pytest.mark.parametrize(
    ("module", "source"),
    [
        (finance_domain_handlers, "FinanceServiceDomain"),
        (report_domain_handlers, "ReportServiceDomain"),
        (inventory_domain_handlers, "InventoryServiceDomain"),
        (ocr_domain_handlers, "OCRServiceDomain"),
    ],
)
def test_domain_publish_preserves_source_priority_and_receipt(module, source):
    bus = MagicMock()
    payload = {"id": 7}
    with patch("app.neuro_bus.bus.get_neuro_bus", side_effect=AssertionError("wrong bus")):
        event_id = module._publish_event(
            "demo.created", payload, bus=bus, priority=EventPriority.HIGH
        )
    bus.publish.assert_called_once()
    event = bus.publish.call_args.args[0]
    assert event_id == event.metadata.event_id
    assert event.event_type == "demo.created"
    assert event.payload == {"id": 7, "source": source}
    assert event.priority == EventPriority.HIGH


@pytest.mark.parametrize(
    "module",
    [finance_domain_handlers, report_domain_handlers, inventory_domain_handlers, ocr_domain_handlers],
)
def test_domain_publish_keeps_failure_boundary(module, caplog):
    bus = MagicMock()
    bus.publish.side_effect = OSError("synthetic failure")
    assert module._publish_event("demo.fail", {}, bus=bus) == ""
    assert any(
        rec.name == module.__name__ and "demo.fail" in rec.message for rec in caplog.records
    )
    bus.publish.assert_called_once()
    bus.reset_mock()
    bus.publish.side_effect = TypeError("synthetic programming error")
    with pytest.raises(TypeError, match="synthetic programming error"):
        module._publish_event("demo.fail", {}, bus=bus)
    bus.publish.assert_called_once()


@pytest.mark.parametrize(
    "module",
    [finance_domain_handlers, report_domain_handlers, inventory_domain_handlers, ocr_domain_handlers],
)
def test_domain_publish_rejected_returns_no_receipt(module, caplog):
    bus = MagicMock()
    bus.publish.return_value = False
    assert module._publish_event("demo.rejected", {}, bus=bus) == ""
    bus.publish.assert_called_once()
    assert any(
        rec.name == module.__name__ and "demo.rejected" in rec.message for rec in caplog.records
    )


def test_service_publish_rejected_returns_no_receipt():
    bus = MagicMock()
    bus.publish.return_value = False
    with patch("app.neuro_bus.event_publisher_mixin.get_neuro_bus", return_value=bus):
        assert _DemoService()._publish_event("demo.rejected", {}) == ""
    bus.publish.assert_called_once()
