"""Production intent path should invoke ConsciousProcessor when handlers exist."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.domain.neuro.processors.coordinator import ProcessorType
from app.neuro_bus.integrations.intent_integration import NeuroIntentRecognizer


def test_conscious_processor_path_used_when_handler_registered():
    recognizer = NeuroIntentRecognizer(base_recognizer=MagicMock())
    fake_processor = MagicMock()
    fake_processor._handlers = {"intent.process": MagicMock()}
    fake_processor.process = MagicMock()

    report = SimpleNamespace(
        success=True,
        data={"intent": "query_order", "confidence": 0.91, "entities": {"k": "v"}},
    )

    with (
        patch(
            "app.domain.neuro.processors.conscious.get_conscious_processor",
            return_value=fake_processor,
        ),
        patch(
            "app.neuro_async_bridge.run_coroutine_on_neuro_loop",
            return_value=report,
        ),
        patch(
            "app.neuro_bus.integrations.intent_integration.get_intent_domain",
        ) as mock_domain,
    ):
        mock_domain.return_value.emit_intent_recognized = MagicMock()
        result = recognizer._build_conscious_result(
            "查一下订单",
            "u1",
            None,
            {},
            0.0,
            ProcessorType.CONSCIOUS,
        )

    assert result.source == "conscious_processor"
    assert result.intent == "query_order"
    recognizer._base.recognize.assert_not_called()


def test_conscious_processor_fallback_to_unified():
    from app.domain.shared_services.unified_intent_recognizer import RecognizerResult

    base = MagicMock()
    base.recognize.return_value = RecognizerResult(
        primary_intent="fallback_intent",
        tool_key="",
        intent_hints=[],
        is_negated=False,
        is_greeting=False,
        is_goodbye=False,
        is_help=False,
        is_confirmation=False,
        is_negation_intent=False,
        is_likely_unclear=False,
        all_matched_tools=[],
        slots={},
        confidence=0.7,
        sources_used=["rule"],
        raw_results={},
    )
    recognizer = NeuroIntentRecognizer(base_recognizer=base)

    with (
        patch(
            "app.domain.neuro.processors.conscious.get_conscious_processor",
            side_effect=ImportError("conscious processor unavailable"),
        ),
        patch(
            "app.neuro_bus.integrations.intent_integration.get_intent_domain",
        ) as mock_domain,
    ):
        mock_domain.return_value.emit_intent_recognized = MagicMock()
        result = recognizer._build_conscious_result(
            "你好",
            "u1",
            None,
            {},
            0.0,
            ProcessorType.CONSCIOUS,
        )

    assert result.source == "unified"
    assert result.intent == "fallback_intent"
    base.recognize.assert_called_once()


def test_submitted_conscious_timeout_keeps_original_charge_and_routing_observation(
    tmp_path, monkeypatch
):
    import asyncio
    import sqlite3
    import threading
    from concurrent.futures import ThreadPoolExecutor

    import app.neuro_async_bridge as bridge
    from app.domain.neuro.processors.conscious import ConsciousProcessor

    db_path = tmp_path / "model-charges.sqlite"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE charges (source TEXT)")

    def charge(source):
        with sqlite3.connect(db_path) as db:
            db.execute("INSERT INTO charges VALUES (?)", (source,))

    processor = ConsciousProcessor(enable_reliability=True)
    original_events = []

    async def started(event):
        original_events.append(event)
        charge("conscious")
        await asyncio.Event().wait()

    processor.register_handler("intent.process", started)
    base = MagicMock()
    base.recognize.side_effect = lambda *args, **kwargs: (
        charge("unified") or {"intent": "fallback", "confidence": 1}
    )
    recognizer = NeuroIntentRecognizer(reflex_arc=MagicMock(), base_recognizer=base)
    recognizer._reflex.process.return_value = SimpleNamespace(triggered=False, confidence=0)
    router = MagicMock()
    router.route.return_value = (None, "original-trace")
    monkeypatch.setattr(
        "app.neuro_bus.routing.cognitive_router.get_cognitive_router", lambda: router
    )
    monkeypatch.setattr(
        "app.domain.neuro.processors.conscious.get_conscious_processor", lambda: processor
    )
    domain = MagicMock()
    monkeypatch.setattr(
        "app.neuro_bus.integrations.intent_integration.get_intent_domain", lambda: domain
    )
    original_bridge = bridge.run_coroutine_on_neuro_loop
    monkeypatch.setattr(
        bridge,
        "run_coroutine_on_neuro_loop",
        lambda coro, timeout: original_bridge(coro, timeout=0.25),
    )

    ready = threading.Event()
    stopped = {}

    async def host():
        stopped["event"] = asyncio.Event()
        stopped["loop"] = asyncio.get_running_loop()
        ready.set()
        await stopped["event"].wait()

    with ThreadPoolExecutor(max_workers=1) as pool:
        host_thread = pool.submit(asyncio.run, host())
        assert ready.wait(5)
        monkeypatch.setattr(bridge, "_neuro_main_loop", stopped["loop"])
        try:
            result = recognizer.recognize(
                "查询提交后超时", "7", context_data={"tenant_id": "9", "run_id": "original"}
            )
        finally:
            stopped["loop"].call_soon_threadsafe(stopped["event"].set)
            host_thread.result(timeout=5)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT source FROM charges").fetchall() == [("conscious",)]
    assert result.intent == "unknown" and result.confidence == 0
    assert result.execution_state == "unknown" and result.requires_reconciliation
    assert len(original_events) == 1 and original_events[0].metadata.event_id == result.event_id
    assert processor.get_stats()["errors"] == 1
    replay = asyncio.run(processor.process(original_events[0]))
    assert not replay.success and replay.data["requires_reconciliation"]
    assert router.record_outcome.call_count == domain.emit_intent_recognized.call_count == 1
    assert not router.record_outcome.call_args.kwargs["success"]
    assert router.record_outcome.call_args.kwargs["trace_id"] == "original-trace"
    base.recognize.assert_not_called()


def test_conscious_processor_does_not_replay_intent_handler_after_charge(tmp_path):
    import asyncio
    import sqlite3

    from app.domain.neuro.processors.conscious import ConsciousProcessor
    from app.neuro_bus.events.events_base import EventMetadata, NeuroEvent

    processor = ConsciousProcessor()
    file = tmp_path / "attempts.sqlite"
    with sqlite3.connect(file) as db:
        db.execute("CREATE TABLE calls (id TEXT)")

    async def handler(event):
        with sqlite3.connect(file) as db:
            db.execute("INSERT INTO calls VALUES (?)", (event.metadata.event_id,))
        raise TimeoutError("effect recorded; reply lost")

    processor.register_handler("intent.process", handler)
    event = NeuroEvent(
        event_type="intent.process",
        payload={"text": "charge"},
        metadata=EventMetadata(domain="intent"),
    )
    report = asyncio.run(processor.process(event))
    assert not report.success
    with sqlite3.connect(file) as db:
        assert db.execute("SELECT id FROM calls").fetchall() == [(event.metadata.event_id,)]
    assert processor.get_stats()["errors"] == 1


def test_concurrent_tenants_do_not_share_conscious_response():
    import asyncio

    from app.domain.neuro.processors.conscious import ConsciousProcessor
    from app.neuro_bus.events.events_base import EventMetadata, NeuroEvent

    processor = ConsciousProcessor()
    calls = []

    async def classify(event):
        calls.append(event.metadata.event_id)
        return {"intent": event.payload["text"]}

    processor.register_handler("intent.process", classify)

    def original_event(tenant, text):
        return NeuroEvent(
            "intent.process",
            {"text": text, "user_id": "same-local-id", "context": {"tenant_id": tenant}},
            metadata=EventMetadata(domain="intent", timestamp=17.1234),
            preserve_queue_identity=True,
        )

    first = original_event("tenant-a", "private-first")
    second = original_event("tenant-b", "private-second")
    assert asyncio.run(processor.process(first)).data == {"intent": "private-first"}
    assert asyncio.run(processor.process(second)).data == {"intent": "private-second"}
    assert asyncio.run(processor.process(first)).data == {"intent": "private-first"}
    assert calls == [first.metadata.event_id, second.metadata.event_id]


def test_original_port_distinguishes_no_provider_from_submitted_or_denied(monkeypatch):
    from contextvars import ContextVar

    import app.neuro_async_bridge as bridge
    from app.domain.neuro.cognition import llm_port
    from app.domain.neuro.cognition.conscious_llm_handler import ConsciousLLMHandler
    from app.domain.neuro.cognition.working_memory import WorkingMemorySnapshot
    from app.domain.neuro.processors.conscious import ConsciousProcessor

    actor = ContextVar("test_intent_actor", default=None)
    processor = ConsciousProcessor()
    memory = MagicMock()
    memory.recall.return_value = WorkingMemorySnapshot()
    handler = ConsciousLLMHandler(llm_port=llm_port.LLMPort(), working_memory=memory)
    processor.register_handler("intent.process", handler.handle)
    monkeypatch.setattr(
        "app.domain.neuro.processors.conscious.get_conscious_processor", lambda: processor
    )
    monkeypatch.setattr(bridge, "_neuro_main_loop", None)
    domain = MagicMock()
    monkeypatch.setattr(
        "app.neuro_bus.integrations.intent_integration.get_intent_domain", lambda: domain
    )
    base = MagicMock()
    base.recognize.return_value = {"intent": "local-rule", "confidence": 1}
    recognizer = NeuroIntentRecognizer(base_recognizer=base)
    history = [{"role": "user", "content": "原会话"}]
    ctx = {"tenant_id": "tenant-a", "run_id": "original-run"}

    def recognize():
        return recognizer._build_conscious_result(
            "读取订单", "owner", history, ctx, 0, ProcessorType.CONSCIOUS
        )

    configured = None
    monkeypatch.setattr(
        llm_port, "_source", llm_port.LLMProviderSource(lambda _: None, lambda: configured)
    )
    # Repeated offline operation must retain rule/context service without opening a circuit.
    for _ in range(7):
        assert recognize().intent == "local-rule"
    assert base.recognize.call_count == 7
    base.recognize.assert_called_with("读取订单", context=history, context_data=ctx)
    calls = []

    class SubmittedProvider:
        is_configured = True

        async def chat_completion(self, messages, **kwargs):
            calls.append((actor.get(), messages[-1]["content"]))
            raise TimeoutError("provider lost its reply after submission")

    configured = SubmittedProvider()
    value = actor.set("owner")
    try:
        unknown = recognize()
    finally:
        actor.reset(value)
    assert unknown.event_id and unknown.requires_reconciliation
    assert unknown.intent == "unknown" and unknown.confidence == 0
    assert calls == [("owner", "读取订单")]
    import pytest

    from app.domain.model_admission_errors import ModelRateLimitError

    class LimitedProvider:
        is_configured = True

        async def chat_completion(self, messages, **kwargs):
            raise ModelRateLimitError(37)

    configured = LimitedProvider()
    with pytest.raises(ModelRateLimitError) as limited:
        recognize()
    assert limited.value.retry_after == 37
    assert base.recognize.call_count == 7
    monkeypatch.setattr(processor._sandbox, "validate", lambda event: False)
    blocked = recognize()
    assert blocked.execution_state == "blocked" and not blocked.requires_reconciliation
    assert calls == [("owner", "读取订单")]
    assert base.recognize.call_count == 7 and domain.emit_intent_recognized.call_count == 9
    assert processor.get_stats()["sandbox_rejected"] == 1
    memory.remember.assert_not_called()
