"""The statutory request audit and the operational worker log serve different readers."""

import asyncio
import json
import logging

from fastapi import BackgroundTasks
from starlette.requests import Request

from app.db.models import User
from app.fastapi_routes import gdpr


def test_anonymization_reason_is_retained_only_in_request_audit(tmp_path, monkeypatch, caplog):
    audit_path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
    monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "1")
    actor = User(id=7001, username="synthetic-audit-owner")
    body = gdpr.GdprEraseRequest(
        reason="Fixture cycle complete",
        confirmation=gdpr.ERASE_CONFIRMATION_PHRASE,
        anonymize_only=True,
    )
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    background = BackgroundTasks()

    async def submit_and_process():
        response = await gdpr.gdpr_erase(body, request, background, actor)
        await background()
        return response

    with caplog.at_level(logging.INFO, logger=gdpr.logger.name):
        receipt = asyncio.run(submit_and_process())

    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["action"] == "gdpr.erase.requested"
    assert audit["actor"] == actor.id
    assert audit["details"]["task_id"] == receipt.task_id
    assert audit["details"]["reason"] == body.reason
    assert audit["details"]["anonymize_only"] is True
    worker_logs = [r.getMessage() for r in caplog.records if r.name == gdpr.logger.name]
    assert any(
        receipt.task_id in message and str(actor.id) in message and "anonymize=True" in message
        for message in worker_logs
    )
    assert all(body.reason not in message for message in worker_logs)
