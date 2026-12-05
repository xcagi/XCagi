"""神经域落地计划：注册表、NeuroUnitOfWork、协调器异常路径意图事件。"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import text

from app.domain.neuro.neuro_uow import NeuroUnitOfWork
from app.domain.neuro.processors.coordinator import (
    ProcessorCoordinator,
    ProcessorType,
    RoutingDecision,
)
from app.neuro_bus.register_all_neuro_domains import register_all_neuro_domains


def test_register_all_neuro_domains_includes_shipment():
    names = register_all_neuro_domains()
    assert "shipment" in names
    assert "intent" in names


def test_neuro_uow_runs_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine("sqlite:///:memory:")
    factory = sessionmaker(bind=engine)
    with NeuroUnitOfWork(session_factory=factory) as session:
        session.execute(text("SELECT 1"))


@pytest.mark.asyncio
async def test_coordinator_exception_triggers_emit_intent_event():
    coord = ProcessorCoordinator()
    decision = RoutingDecision(
        processor_type=ProcessorType.CONSCIOUS,
        confidence=0.5,
        reason="test",
    )
    with (
        patch.object(coord, "route", return_value=decision),
        patch.object(coord, "_process_conscious", side_effect=TimeoutError("handler timed out")),
        patch.object(coord, "_process_reflex", side_effect=TimeoutError("reflex timed out")),
        patch.object(coord, "_emit_intent_event", new_callable=AsyncMock) as em,
    ):
        report = await coord.process("hello", "user1", {})
        assert report.success is False
        em.assert_awaited()


def test_neuro_domains_package_imports():
    from app.neuro_domains import (
        NeuroUnitOfWork,
        ShipmentNeuroDomain,
        get_processor_coordinator,
        get_shipment_domain,
    )

    assert ShipmentNeuroDomain.domain_name == "shipment"
    assert get_shipment_domain() is not None
    assert get_processor_coordinator() is not None
    assert NeuroUnitOfWork is not None


@pytest.mark.asyncio
async def test_coordinator_preserves_unknown_effect_and_reflex_only_before_submission(tmp_path):
    import sqlite3

    from app.domain.neuro.processors.conscious import ConsciousProcessor

    processor = ConsciousProcessor()
    coord = ProcessorCoordinator(conscious=processor)
    decision = RoutingDecision(ProcessorType.CONSCIOUS, 0.9, "explicit model policy")
    db_path = tmp_path / "intent-effects.sqlite"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE charged (event_id TEXT)")

    async def submitted(event):
        with sqlite3.connect(db_path) as db:
            db.execute("INSERT INTO charged VALUES (?)", (event.metadata.event_id,))
        raise TimeoutError("effect committed; acknowledgement unavailable")

    # A real greeting would normally get an immediate Reflex reply, but a model
    # policy can explicitly route that same input to Conscious.
    with (
        patch.object(coord, "route", return_value=decision),
        patch("app.domain.neuro.processors.coordinator.get_intent_domain") as domain,
    ):
        offline = await coord.process("你好", "tenant-owner", {"tenant_id": "one"})
        assert offline.success and offline.fallback_used
        assert offline.processor_used == ProcessorType.REFLEX
        processor.register_handler("intent.process", submitted)
        disputed = await coord.process("你好", "tenant-owner", {"tenant_id": "one"})
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT event_id FROM charged").fetchall() == [(disputed.event_id,)]
        assert not disputed.success and not disputed.fallback_used
        assert disputed.result["requires_reconciliation"] is True
        assert disputed.processor_used == ProcessorType.CONSCIOUS
        assert coord.get_stats()["fallbacks"] == 1
        domain.return_value.emit_intent_failed.assert_called_once()
        domain.return_value.emit_intent_recognized.assert_called_once()

        from app.domain.model_admission_errors import ModelConcurrencyLimitError

        async def denied(event):
            raise ModelConcurrencyLimitError(7)

        processor.register_handler("intent.process", denied)
        with pytest.raises(ModelConcurrencyLimitError) as refusal:
            await coord.process("你好", "tenant-owner", {"tenant_id": "one"})
        assert refusal.value.retry_after == 7
        assert coord.get_stats()["fallbacks"] == 1
        domain.return_value.emit_intent_recognized.assert_called_once()
