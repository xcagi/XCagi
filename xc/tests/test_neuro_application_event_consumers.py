"""核心 app service NeuroBus「真实落地」验证。

证明三个先前「只发布、无消费」的服务事件，现在被消费者消费并产生**持久副作用**
（``neuro_event_log`` 落库）—— 即 produce → consume → durable side-effect 在默认路径成立。

DB 后端无关：测试将 ``app.db.SessionLocal`` 指向临时 SQLite（消费者在调用时才 import 该名字），
聚焦于「事件被消费并写下一条可查询的持久记录」这一行为本身。
"""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.neuro_bus.bus import NeuroBus, get_neuro_bus
from app.neuro_bus.domains.application_event_consumers import (
    register_application_event_consumers,
)
from app.neuro_bus.events.events_base import EventMetadata, NeuroEvent


@pytest.fixture
def sqlite_sessionlocal(monkeypatch, tmp_path):
    """将 app.db.SessionLocal 指向独立临时 SQLite，并建好 neuro_event_log 表。"""
    from app.db.models.neuro_event_log import NeuroEventLog

    engine = create_engine(f"sqlite:///{tmp_path / 'neuro_test.db'}")
    NeuroEventLog.__table__.create(bind=engine, checkfirst=True)
    test_session = sessionmaker(bind=engine)
    monkeypatch.setattr("app.db.SessionLocal", test_session, raising=False)
    return test_session


def _publish_event(bus: NeuroBus, event_type: str, payload: dict, domain: str) -> None:
    meta = EventMetadata(domain=domain, source="test")
    bus.publish(NeuroEvent(event_type=event_type, payload=payload, metadata=meta))


def _rows_with_nonce(session_factory, nonce: str):
    from app.db.models.neuro_event_log import NeuroEventLog

    with session_factory() as db:
        return db.query(NeuroEventLog).filter(NeuroEventLog.payload.like(f"%{nonce}%")).all()


@pytest.mark.asyncio
async def test_three_consumers_write_durable_event_log(sqlite_sessionlocal):
    """三个核心 app service 事件各自被消费并落一条持久 neuro_event_log。"""
    bus = NeuroBus(enable_metrics=False)
    register_application_event_consumers(bus)
    await bus.start()
    try:
        nonce = uuid4().hex
        _publish_event(
            bus,
            "application.products.imported",
            {"count": 3, "customer_id": nonce, "source": "test"},
            "product",
        )
        _publish_event(
            bus,
            "application.conversation.message_saved",
            {"session_id": nonce, "user_id": "u1", "role": "user", "intent": "x"},
            "ai_service",
        )
        _publish_event(
            bus,
            "application.customer.changed",
            {"action": "created", "customer_id": nonce, "customer_name": "n", "tenant_id": "t"},
            "customer",
        )
        await asyncio.sleep(0.4)
    finally:
        await bus.stop()

    rows = _rows_with_nonce(sqlite_sessionlocal, nonce)
    got_types = {r.event_type for r in rows}
    assert got_types == {
        "application.products.imported",
        "application.conversation.message_saved",
        "application.customer.changed",
    }, f"missing durable rows, got: {got_types}"
    for r in rows:
        assert r.created_at is not None
        assert r.domain in {"product", "ai_service", "customer"}
        assert nonce in r.payload


@pytest.mark.asyncio
async def test_real_startup_registration_wires_consumer(sqlite_sessionlocal):
    """走真实启动注册编排（register_domain_handlers_for_runtime，本环境为 handlers-via-mod 目录驱动），
    证明消费者经生产注册路径挂载到总线并产生持久副作用——而非仅靠测试内手工 subscribe。"""
    from app.mod_sdk.neuro_bus_handler_registry import (
        is_neuro_bus_handlers_via_mod_enabled,
        register_domain_handlers_for_runtime,
    )

    bus = NeuroBus(enable_metrics=False)
    await bus.start()
    try:
        result = await register_domain_handlers_for_runtime(bus)
        # 经生产注册编排后，application.products.imported 必须有消费者订阅
        assert "application.products.imported" in getattr(bus, "_handlers", {}), (
            f"consumer not wired via real registration path "
            f"(handlers_via_mod={is_neuro_bus_handlers_via_mod_enabled()}, result={result})"
        )

        for event_type in (
            "application.chat.received",
            "application.chat.completed",
            "application.approval.changed",
        ):
            assert event_type in bus._handlers

        nonce = uuid4().hex
        _publish_event(
            bus,
            "application.products.imported",
            {"count": 1, "customer_id": nonce, "source": "startup-path"},
            "product",
        )
        await asyncio.sleep(0.4)
    finally:
        await bus.stop()

    rows = _rows_with_nonce(sqlite_sessionlocal, nonce)
    assert any(r.event_type == "application.products.imported" for r in rows), (
        "real startup registration path did not deliver event to durable consumer"
    )


@pytest.mark.asyncio
async def test_consumer_persists_original_event_envelope(sqlite_sessionlocal):
    from app.db.models.neuro_event_log import NeuroEventLog
    from app.neuro_bus.domains.application_event_consumers import handle_conversation_message_saved

    parent = NeuroEvent("conversation.parent", {}).with_trace("technical-trace")
    child = NeuroEvent(
        "application.conversation.message_saved",
        {"session_id": "conversation-test"},
        metadata=parent.metadata.child(),
    )
    result = await handle_conversation_message_saved(child)
    assert result["success"] is True
    with sqlite_sessionlocal() as db:
        row = db.get(NeuroEventLog, result["event_log_id"])
        assert row is not None
        assert row.event_id == child.metadata.event_id
        assert row.correlation_id == parent.metadata.correlation_id
        assert row.causation_id == parent.metadata.event_id
        assert row.trace_id == "technical-trace"
        assert row.span_id == child.metadata.span_id
        assert row.parent_span_id == parent.metadata.span_id


@pytest.mark.asyncio
async def test_chat_and_approval_observations_persist_scoped_identity(sqlite_sessionlocal):
    from app.db.models.neuro_event_log import NeuroEventLog

    bus = NeuroBus(enable_metrics=False)
    register_application_event_consumers(bus)
    register_application_event_consumers(bus)
    first = NeuroEvent(
        "application.chat.received",
        {"tenant_id": "1", "turn_id": "turn-a", "task_id": "task-a", "message_preview": "private"},
        metadata=EventMetadata(domain="ai_service", correlation_id="chat-a"),
    )
    completed = NeuroEvent(
        "application.chat.completed",
        {
            "tenant_id": "1",
            "turn_id": "turn-a",
            "task_id": "task-a",
            "run_id": "run-a",
            "execution_state": "awaiting_approval",
            "history_status": "saved",
            "message_ids": [41, 42],
            "success": True,
            "message_preview": "private",
            "response_keys": ["private"],
        },
        metadata=first.metadata.child(),
    )
    other = NeuroEvent(
        "application.chat.received",
        {"tenant_id": "2", "turn_id": "turn-a", "task_id": "task-b"},
        metadata=EventMetadata(domain="ai_service", correlation_id="chat-b"),
    )
    approval = NeuroEvent(
        "application.approval.changed",
        {
            "tenant_id": "1",
            "approval_request_no": "A-1",
            "approval_row_id": "7",
            "action": "created",
            "decision": "private",
        },
        metadata=EventMetadata(domain="safety", correlation_id="approval-a"),
    )
    decided = NeuroEvent(
        "application.approval.changed",
        {
            "tenant_id": "1",
            "approval_request_no": "A-1",
            "approval_row_id": "7",
            "action": "rejected",
        },
        metadata=approval.metadata.child(),
    )
    events = (first, completed, other, approval, decided)
    await bus.start()
    try:
        for event in events:
            assert bus.publish(event)
        for _ in range(100):
            with sqlite_sessionlocal() as db:
                if db.query(NeuroEventLog).count() == len(events):
                    break
            await asyncio.sleep(0.02)
    finally:
        await bus.stop()

    with sqlite_sessionlocal() as db:
        rows = db.query(NeuroEventLog).all()
        assert len(rows) == len(events)
        by_id = {row.event_id: row for row in rows}
        for event in events:
            row = by_id[event.metadata.event_id]
            assert row.correlation_id == event.metadata.correlation_id
            assert row.causation_id == event.metadata.causation_id
            assert "private" not in row.payload
        payload = json.loads(by_id[completed.metadata.event_id].payload)
        assert payload["task_id"] == "task-a"
        assert payload["run_id"] == "run-a"
        assert payload["message_ids"] == [41, 42]
        assert payload["execution_state"] == "awaiting_approval"
        assert payload["history_status"] == "saved"
        assert json.loads(by_id[other.metadata.event_id].payload)["tenant_id"] == "2"
        assert json.loads(by_id[decided.metadata.event_id].payload)["action"] == "rejected"


@pytest.mark.asyncio
async def test_oversized_audit_retains_parseable_identity(sqlite_sessionlocal):
    from app.db.models.neuro_event_log import NeuroEventLog
    from app.neuro_bus.domains.application_event_consumers import handle_conversation_message_saved

    event = NeuroEvent(
        "application.conversation.message_saved",
        {"session_id": "session-a", "message_id": 41, "intent": "x" * 5000},
    )
    result = await handle_conversation_message_saved(event)
    with sqlite_sessionlocal() as db:
        row = db.get(NeuroEventLog, result["event_log_id"])
        assert len(row.payload) <= 4000
        assert json.loads(row.payload) == {
            "_audit_truncated": True,
            "session_id": "session-a",
            "message_id": 41,
        }


@pytest.mark.asyncio
async def test_audit_database_failure_is_not_acknowledged(sqlite_sessionlocal):
    from app.db.models.neuro_event_log import NeuroEventLog

    bus = NeuroBus(enable_metrics=False)
    register_application_event_consumers(bus)
    event = NeuroEvent(
        "application.approval.changed",
        {"approval_id": "7", "action": "created"},
        metadata=EventMetadata(domain="safety"),
    )
    assert await bus._dispatch_event(event) == "handled"
    engine = sqlite_sessionlocal.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE neuro_event_log RENAME TO temporarily_unavailable")
    failed = NeuroEvent(
        "application.approval.changed",
        {"approval_id": "7", "action": "rejected"},
        metadata=event.metadata.child(),
    )
    try:
        assert await bus._dispatch_event(failed) == "handler_failed"
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE temporarily_unavailable RENAME TO neuro_event_log"
            )
    with sqlite_sessionlocal() as db:
        assert db.query(NeuroEventLog).count() == 1
    assert await bus._dispatch_event(failed) == "handled"
    with sqlite_sessionlocal() as db:
        assert db.query(NeuroEventLog).count() == 2
