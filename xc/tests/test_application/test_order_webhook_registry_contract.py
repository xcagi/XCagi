from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.application import order_webhook_registry


@pytest.mark.parametrize(
    "payload",
    [
        {"tenants": ["bad"]},
        {"tenants": "bad"},
        {"tenants": {"1": None}},
        {"tenants": {"1": 42}},
        {"tenants": {"1": {"url": "https://wrong.example"}}},
        {"tenants": {"1": "bad"}},
    ],
)
def test_malformed_registry_shape_returns_empty(monkeypatch, tmp_path: Path, payload) -> None:
    monkeypatch.setattr(order_webhook_registry, "get_data_dir", lambda: str(tmp_path))
    (tmp_path / "order_webhooks.json").write_text(json.dumps(payload), encoding="utf-8")
    assert order_webhook_registry.list_webhooks(1) == []


def test_registry_preserves_valid_rows_and_tenant_isolation(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(order_webhook_registry, "get_data_dir", lambda: str(tmp_path))
    row = {"url": "https://one.example/h"}
    path = tmp_path / "order_webhooks.json"
    assert order_webhook_registry.list_webhooks(1) == []
    path.write_text("{invalid", encoding="utf-8")
    assert order_webhook_registry.list_webhooks(1) == []
    path.write_text(
        json.dumps({"tenants": {"1": [None, row, 1], "2": [{"url": "https://two.example/h"}]}}),
        encoding="utf-8",
    )
    assert order_webhook_registry.list_webhooks(1) == [row]
    assert order_webhook_registry.list_webhooks(9) == []
