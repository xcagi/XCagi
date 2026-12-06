"""SLO histogram metrics: login duration + chat stream first-byte."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families


@pytest.fixture
def metrics_database(tmp_path, monkeypatch):
    from app.db import get_runtime_engine
    from app.db.db_base import Base

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'metrics.sqlite3'}")
    engine = get_runtime_engine()
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def client(metrics_database, monkeypatch):
    from tests.fixtures.app_factory import get_test_fastapi_app, prime_test_env

    prime_test_env()
    monkeypatch.setattr("app.fastapi_app.factory._app_singleton", None)
    with TestClient(get_test_fastapi_app(), raise_server_exceptions=False) as test_client:
        yield test_client


def test_request_and_worker_transactions_are_independent(metrics_database):
    with metrics_database.begin() as setup:
        setup.exec_driver_sql("CREATE TABLE isolation_probe (value INTEGER)")
    with metrics_database.connect() as writer:
        writer.exec_driver_sql("INSERT INTO isolation_probe VALUES (1)")
        with metrics_database.connect() as reader:
            assert reader.exec_driver_sql("SELECT COUNT(*) FROM isolation_probe").scalar_one() == 0
        writer.commit()
    with metrics_database.connect() as reader:
        assert reader.exec_driver_sql("SELECT COUNT(*) FROM isolation_probe").scalar_one() == 1


def _metrics_text(client: TestClient) -> str:
    r = client.get("/metrics")
    assert r.status_code == 200
    return r.text


def _sample(text: str, name: str, **labels: str) -> float:
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name and sample.labels == labels:
                return sample.value
    return 0.0


def test_auth_login_duration_histogram_after_invalid_login(client: TestClient):
    before = _metrics_text(client)
    response = client.post(
        "/api/auth/login",
        json={"username": "", "password": "", "account_kind": "personal"},
    )
    after = _metrics_text(client)
    assert response.status_code == 200
    assert response.json()["error"]["code"] == "INVALID_INPUT"
    sample = "auth_login_duration_seconds_count"
    assert _sample(after, sample, auth_method="password") == (
        _sample(before, sample, auth_method="password") + 1
    )


def test_chat_stream_first_byte_metric_on_stream(client: TestClient):
    async def _fake_stream(request, body, *, ai_tier: str):
        yield b'data: {"type":"token","text":"hi"}\n\n'

    # CI 默认跳过 legacy compat；chat/stream 在该 router 内，测试内按需挂载。
    from app.fastapi_routes.domains.conversation.compat_routes import router as chat_router

    client.app.include_router(chat_router, prefix="/api")

    # chat/stream 非 CSRF 豁免；先 GET 拿 token 再 POST。
    client.get("/api/health")
    csrf = client.cookies.get("csrf_token") or ""
    before = _metrics_text(client)

    with patch(
        "app.fastapi_routes.domains.conversation.compat_routes.compat_chat_stream_async",
        new=_fake_stream,
    ):
        with patch(
            "app.fastapi_routes.domains.conversation.compat_routes.assert_p2_elevated_claim_or_raise",
            return_value=None,
        ):
            r = client.post(
                "/api/ai/chat/stream",
                json={"message": "probe"},
                headers={"X-CSRF-Token": csrf},
            )
    assert r.status_code == 200
    text = _metrics_text(client)
    sample = "chat_stream_first_byte_seconds_count"
    assert _sample(text, sample, model="stream", tenant_id="redacted") == (
        _sample(before, sample, model="stream", tenant_id="redacted") + 1
    )
