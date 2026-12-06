"""测试 MODstore 订单事件桥接（payment.paid → FHD NeuroBus + 回款核销）。"""

from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.domain.shared_services.order_event_bridge import (
    PAID_EVENT_TYPE,
    event_dedup_key,
    ingest_paid_event,
    parse_paid_envelope,
    verify_signature,
)

_ENVELOPE = {
    "id": "payment.paid:MOD123",
    "type": "payment.paid",
    "version": 1,
    "source": "modstore-python",
    "aggregate_id": "MOD123",
    "created_at": 1710000000,
    "data": {
        "out_trade_no": "MOD123",
        "user_id": 42,
        "subject": "企业版月费",
        "total_amount": "99.00",
        "order_kind": "plan",
    },
}


@pytest.fixture(autouse=True)
def _isolated_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))


@pytest.mark.usefixtures("running_order_bus")
class TestParsePaidEnvelope:
    def test_parses_valid(self):
        data = parse_paid_envelope(_ENVELOPE)
        assert data is not None
        assert data["out_trade_no"] == "MOD123"
        assert data["user_id"] == 42

    @pytest.mark.parametrize(
        "amount,expected", [(0, "0"), (0.0, "0.0"), ("0.00", "0.00"), ("12.50", "12.50")]
    )
    def test_keeps_paid_amount_in_customer_receipt(self, monkeypatch, tmp_path, amount, expected):
        from app.domain.shared_services.user_cs_pipeline import _pipeline_file

        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        data = dict(_ENVELOPE["data"], total_amount=amount)
        assert ingest_paid_event(dict(_ENVELOPE, data=data))["accepted"]
        receipt = json.loads(_pipeline_file(data["user_id"]).read_bytes())["reconciliation"]
        assert (receipt["order_ref"], receipt["amount_yuan"]) == (data["out_trade_no"], expected)

    @pytest.mark.parametrize("amount", [None, "", " ", True, {}, "-1", "NaN", "Infinity"])
    def test_invalid_amount_leaves_no_receipt_and_same_event_can_retry(
        self, monkeypatch, tmp_path, amount
    ):
        from app.domain.shared_services.user_cs_pipeline import _pipeline_file

        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        data = dict(_ENVELOPE["data"], total_amount=amount)
        assert ingest_paid_event(dict(_ENVELOPE, data=data)) == {
            "accepted": False,
            "reason": "invalid_envelope",
        }
        assert not _pipeline_file(data["user_id"]).exists()
        response = ingest_paid_event(_ENVELOPE)
        assert response["accepted"] and not response["deduped"]
        receipt = json.loads(_pipeline_file(data["user_id"]).read_bytes())["reconciliation"]
        assert receipt["amount_yuan"] == "99.00"

    def test_rejects_wrong_type(self):
        env = dict(_ENVELOPE, type="refund.approved")
        assert parse_paid_envelope(env) is None

    def test_rejects_missing_field(self):
        env = dict(_ENVELOPE)
        env["data"] = {"out_trade_no": "MOD123"}  # 缺 user_id/total_amount
        assert parse_paid_envelope(env) is None

    def test_rejects_non_dict_body(self):
        assert parse_paid_envelope([]) is None
        assert parse_paid_envelope(None) is None

    def test_rejects_non_dict_data(self):
        env = dict(_ENVELOPE, data="not-a-dict")
        assert parse_paid_envelope(env) is None


class TestEventDedupKey:
    def test_uses_id(self):
        assert event_dedup_key(_ENVELOPE) == "payment.paid:MOD123"

    def test_fallback_aggregate_id(self):
        env = {"aggregate_id": "MOD9"}
        assert event_dedup_key(env) == "MOD9"

    def test_empty(self):
        assert event_dedup_key({}) == ""


class TestVerifySignature:
    def test_fails_closed_when_no_secret(self):
        with patch("app.domain.shared_services.order_event_bridge.bridge_secret", return_value=""):
            assert verify_signature(b"{}", "sha256=abc") is False

    @pytest.mark.parametrize("signature", [None, "", "签名"])
    def test_transport_rejects_unsigned_or_invalid_input_before_parsing(
        self, monkeypatch, signature
    ):
        monkeypatch.setenv("MODSTORE_ORDER_WEBHOOK_SECRET", "temporary-test-key")
        with patch("app.domain.shared_services.order_event_bridge.parse_paid_envelope") as parse:
            result = ingest_paid_event({}, raw=b"{}", hmac_signature=signature)
        assert result == {"accepted": False, "reason": "invalid_signature"}
        parse.assert_not_called()

    def test_valid_signature(self):
        secret = "s3cret"
        raw = b'{"type":"payment.paid"}'
        ts, eid = "1710000000", "payment.paid:MOD123"
        # 与 MODstore webhook_dispatcher._signature 一致：HMAC(secret, "{ts}.{id}.{body}")
        expected = hmac.new(
            secret.encode(), f"{ts}.{eid}.".encode() + raw, hashlib.sha256
        ).hexdigest()
        with patch(
            "app.domain.shared_services.order_event_bridge.bridge_secret", return_value=secret
        ):
            assert verify_signature(raw, f"sha256={expected}", timestamp=ts, event_id=eid) is True

    def test_invalid_signature(self):
        secret = "s3cret"
        with patch(
            "app.domain.shared_services.order_event_bridge.bridge_secret", return_value=secret
        ):
            assert verify_signature(b"{}", "sha256=deadbeef") is False

    def test_missing_signature_rejected(self):
        secret = "s3cret"
        with patch(
            "app.domain.shared_services.order_event_bridge.bridge_secret", return_value=secret
        ):
            assert verify_signature(b"{}", None) is False


@pytest.fixture
async def running_order_bus(monkeypatch):
    from app.neuro_bus import bus as bus_module

    bus = bus_module.NeuroBus()
    monkeypatch.setattr(bus_module, "_neuro_bus", bus)
    await bus.start()
    try:
        yield bus
    finally:
        await bus.stop()


@pytest.mark.usefixtures("running_order_bus")
class TestIngestPaidEvent:
    def test_accepts_and_dedups(self):
        with (
            patch(
                "app.domain.shared_services.order_event_bridge.emit_paid_event", return_value=True
            ) as emit,
            patch(
                "app.domain.shared_services.order_event_bridge._record_reconciliation_if_user"
            ) as rec,
        ):
            first = ingest_paid_event(_ENVELOPE)
            second = ingest_paid_event(_ENVELOPE)
        assert first["accepted"] is True
        assert first["deduped"] is False
        assert second["accepted"] is True
        assert second["deduped"] is True
        assert emit.call_count == 1
        rec.assert_called_once()

    def test_rejects_invalid_envelope(self):
        with patch("app.domain.shared_services.order_event_bridge.emit_paid_event") as emit:
            result = ingest_paid_event({"type": "refund.approved"})
        assert result["accepted"] is False
        assert result["reason"] == "invalid_envelope"
        emit.assert_not_called()

    def test_rejects_bad_signature(self):
        secret = "s3cret"
        with (
            patch(
                "app.domain.shared_services.order_event_bridge.bridge_secret", return_value=secret
            ),
            patch("app.domain.shared_services.order_event_bridge.emit_paid_event") as emit,
        ):
            result = ingest_paid_event(
                _ENVELOPE,
                hmac_signature="sha256=bad",
                raw=b"{}",
                timestamp="1710000000",
                event_id="payment.paid:MOD123",
            )
        assert result["accepted"] is False
        assert result["reason"] == "invalid_signature"
        emit.assert_not_called()

    def test_returns_emitted_flag(self):
        with (
            patch(
                "app.domain.shared_services.order_event_bridge.emit_paid_event", return_value=False
            ),
            patch(
                "app.domain.shared_services.order_event_bridge._record_reconciliation_if_user"
            ) as rec,
        ):
            result = ingest_paid_event(_ENVELOPE)
        assert result["emitted"] is False
        rec.assert_called_once()

    def test_ties_to_reconciliation(self):
        # 触发履约样板：应调用 record_reconciliation
        with (
            patch(
                "app.domain.shared_services.order_event_bridge.emit_paid_event", return_value=True
            ),
            patch("app.domain.shared_services.user_cs_pipeline.record_reconciliation") as rec,
        ):
            ingest_paid_event(_ENVELOPE)
        rec.assert_called_once()
        args = rec.call_args
        assert args[0][0] == 42  # user_id
        assert args[1]["amount_yuan"] == "99.00"
        assert args[1]["order_ref"] == "MOD123"


class TestBridgeSecretEnv:
    def test_reads_from_env(self, monkeypatch) -> None:
        monkeypatch.setenv("MODSTORE_ORDER_WEBHOOK_SECRET", "  env-secret  ")
        from app.domain.shared_services.order_event_bridge import bridge_secret

        assert bridge_secret() == "env-secret"

    def test_empty_when_unset(self, monkeypatch) -> None:
        monkeypatch.delenv("MODSTORE_ORDER_WEBHOOK_SECRET", raising=False)
        from app.domain.shared_services.order_event_bridge import bridge_secret

        assert bridge_secret() == ""


class TestEmitPaidEvent:
    def test_publishes_to_neuro_bus(self) -> None:
        from app.domain.shared_services.order_event_bridge import emit_paid_event

        bus = MagicMock()
        bus.publish.return_value = True
        with patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus):
            assert emit_paid_event(_ENVELOPE["data"]) is True
        bus.publish.assert_called_once()

    def test_false_when_publish_returns_false(self) -> None:
        from app.domain.shared_services.order_event_bridge import emit_paid_event

        bus = MagicMock()
        bus.publish.return_value = False
        with patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus):
            assert emit_paid_event(_ENVELOPE["data"]) is False

    def test_false_on_exception(self) -> None:
        from app.domain.shared_services.order_event_bridge import emit_paid_event

        bus = MagicMock()
        bus.publish.side_effect = RedisConnectionError("event bus Redis transport unavailable")
        with patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus):
            assert emit_paid_event(_ENVELOPE["data"]) is False


class TestRecordReconciliation:
    def test_skips_when_no_user_id(self) -> None:
        from app.domain.shared_services.order_event_bridge import _record_reconciliation_if_user

        with patch("app.domain.shared_services.user_cs_pipeline.record_reconciliation") as rec:
            _record_reconciliation_if_user({"user_id": 0, "out_trade_no": "MOD0"})
        rec.assert_not_called()

    def test_records_reconciliation(self) -> None:
        from app.domain.shared_services.order_event_bridge import _record_reconciliation_if_user

        with patch("app.domain.shared_services.user_cs_pipeline.record_reconciliation") as rec:
            _record_reconciliation_if_user(_ENVELOPE["data"])
        rec.assert_called_once()

    def test_swallows_exception(self) -> None:
        from app.domain.shared_services.order_event_bridge import _record_reconciliation_if_user

        with patch(
            "app.domain.shared_services.user_cs_pipeline.record_reconciliation",
            side_effect=PermissionError("reconciliation file is not writable"),
        ):
            _record_reconciliation_if_user(_ENVELOPE["data"])  # 不应抛异常


async def test_unconfirmed_reconciliation_survives_reopen_without_republishing(running_order_bus):
    import asyncio

    from app.domain.shared_services.user_cs_pipeline import _pipeline_file

    seen = []
    delivered = asyncio.Event()

    async def receive(event):
        seen.append(event.payload["out_trade_no"])
        delivered.set()

    running_order_bus.subscribe("order.paid", receive)
    destination = _pipeline_file(42)
    destination.mkdir()
    first = ingest_paid_event(_ENVELOPE)
    assert not first["accepted"] and first["emitted"] and first["reconciliation_required"]
    await asyncio.wait_for(delivered.wait(), 5)
    destination.rmdir()
    retry = ingest_paid_event(_ENVELOPE)
    assert retry["reason"] == "delivery_unknown" and retry["reconciliation_required"]
    assert not destination.exists() and seen == ["MOD123"]



async def test_paid_delivery_and_durable_receipts_share_original_event_chain(running_order_bus):
    import asyncio
    from contextlib import closing

    from app.desktop_runtime.desktop_runtime_paths import get_desktop_data_dir
    from app.neuro_bus.event_store import EventStore, EventStoreMode

    delivered = asyncio.Event()
    events = []

    async def receive(event):
        events.append(event)
        if len(events) == 2:
            delivered.set()

    running_order_bus.subscribe("order.paid", receive)
    other = {
        **_ENVELOPE,
        "id": "payment.paid:MOD456",
        "aggregate_id": "MOD456",
        "data": {**_ENVELOPE["data"], "out_trade_no": "MOD456"},
    }
    for envelope in (_ENVELOPE, other):
        result = ingest_paid_event(envelope)
        assert result["accepted"] and not result["deduped"]
    await asyncio.wait_for(delivered.wait(), 5)

    path = get_desktop_data_dir() / "data" / "order_event_receipts.sqlite"
    by_order = {event.payload["out_trade_no"]: event for event in events}
    snapshots = {}
    with closing(EventStore(EventStoreMode.SQLITE, str(path))) as store:
        for envelope in (_ENVELOPE, other):
            correlation = hashlib.sha256(event_dedup_key(envelope).encode()).hexdigest()
            identity = "modstore.payment.paid:" + correlation
            started = store.get_admitted_event(identity)
            completed = store.get_admitted_event(identity + ":complete")
            published = by_order[envelope["data"]["out_trade_no"]]
            assert started is not None and completed is not None
            assert started.metadata.correlation_id == correlation
            assert started.metadata.causation_id is None
            for child in (published, completed):
                assert child.metadata.correlation_id == correlation
                assert child.metadata.causation_id == started.metadata.event_id
                assert child.metadata.parent_span_id == started.metadata.span_id
            assert len({event.metadata.event_id for event in (started, published, completed)}) == 3
            snapshots[identity] = started.to_dict()
            snapshots[identity + ":complete"] = completed.to_dict()
    assert len({event.metadata.correlation_id for event in events}) == 2

    # A delivery replay must not rewrite the original markers or repeat side effects.
    assert ingest_paid_event(_ENVELOPE)["deduped"] is True
    with closing(EventStore(EventStoreMode.SQLITE, str(path))) as store:
        for identity, snapshot in snapshots.items():
            original = store.get_admitted_event(identity)
            assert original is not None and original.to_dict() == snapshot
    assert len(events) == 2
