"""Regression tests for converged tool validation and permission checks (#3414)."""

from __future__ import annotations

from types import SimpleNamespace

from app.application.agent_orchestrator import tool_executor


def test_execute_step_skips_duplicate_schema_validation_and_passes_resolved_spec(monkeypatch):
    schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    }
    spec = SimpleNamespace(
        tool_id="products",
        action="query",
        schema_digest="digest-123",
        input_schema=schema,
        availability="always",
        is_read_only_call=lambda _params: True,
    )
    validation = SimpleNamespace(
        ok=True,
        tool_id="products",
        action="query",
        spec=spec,
        normalized_params={"query": "milk"},
    )
    schema_calls = []
    denial_specs = []

    monkeypatch.setattr(tool_executor, "validate_tool_call", lambda *_a, **_kw: validation)
    monkeypatch.setattr(
        tool_executor,
        "validate_schema_object",
        lambda *_a, **_kw: (schema_calls.append(1) or True, ""),
    )

    def fake_actor_denial(_tool_id, _action, _ctx, _params=None, **kwargs):
        denial_specs.append(kwargs.get("resolved_spec"))
        return {"success": False, "error_code": "tool_permission_denied", "message": "denied"}

    monkeypatch.setattr(
        "app.application.agent_orchestrator.tool_permission.actor_tool_denial",
        fake_actor_denial,
    )

    step = SimpleNamespace(step_index=0, tool_id="products", action="query", params={"query": "milk"})
    result = tool_executor.AgentToolExecutor().execute(
        step,
        runtime_context={"tool_schema_digest": "digest-123"},
    )

    assert result["error_code"] == "tool_permission_denied"
    assert schema_calls == []
    assert denial_specs == [spec]
