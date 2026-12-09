"""Mod communication keeps caller data available without copying it into logs."""

from __future__ import annotations

import logging

import pytest

from app.infrastructure.mods.comms import ModCommsRegistry, get_caller_mod_id


def test_comms_logs_only_operational_metadata(caplog: pytest.LogCaptureFixture) -> None:
    registry = ModCommsRegistry()
    source = "customer-source-id"
    target = "customer-target-id"
    channel = "customer-account.lookup"
    payload = {"contact": "customer-only-value"}

    def customer_handler(value):
        assert get_caller_mod_id() == source
        return value

    with caplog.at_level(logging.DEBUG, logger="app.infrastructure.mods.comms"):
        registry.register(target, channel, customer_handler)
        assert registry.call(source, target, channel, payload) is payload
        assert get_caller_mod_id() is None
        assert registry.unregister_all(target) == 1
        assert not registry.has_handler(target, channel)

    records = [
        record for record in caplog.records if record.name == "app.infrastructure.mods.comms"
    ]
    assert len(records) == 3
    assert records[-1].getMessage() == "Mod comms cleared 1 channel(s)"
    for record in records:
        logged = record.getMessage() + repr(record.args)
        for customer_data in (source, target, channel, "customer_handler", payload["contact"]):
            assert customer_data not in logged
