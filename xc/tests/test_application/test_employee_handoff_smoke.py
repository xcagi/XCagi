"""Opt-in registered-read handoff smoke with file-backed SQLite and fixture actors."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.application.agent_orchestrator.tool_permission import drop_process_idempotency_memory
from app.db.models.purchase_unit import PurchaseUnit
from app.infrastructure.tenant_scope import tenant_scope
from scripts.dev.verify_handoff_smoke import verify_receipts

from .test_employee_handoff_durability import _commit
from .test_employee_handoff_durability import customers_db as customers_db
from .test_employee_handoff_durability import handoff_env as handoff_env
from .test_employee_handoff_durability import trusted_actor as trusted_actor
from .test_employee_handoff_e25 import CUSTOMER, _start


@pytest.mark.skipif("HANDOFF_SMOKE_OUTPUT" not in os.environ, reason="opt-in handoff campaign")
def test_registered_read_campaign(handoff_env, monkeypatch):
    start, count = int(os.environ["HANDOFF_FIRST_ROUND"]), int(os.environ["HANDOFF_ROUNDS"])
    assert 0 <= start < 1000 and 1 <= count <= 25 and start + count <= 1000
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    assert sha == os.environ["HANDOFF_SOURCE_SHA"]
    original_execute = AgentToolExecutor.execute
    executions = []

    def count_execution(self, step, *, runtime_context):
        executions.append((step.step_id, step.tool_id, step.action))
        return original_execute(self, step, runtime_context=runtime_context)

    monkeypatch.setattr(AgentToolExecutor, "execute", count_execution)
    with tenant_scope(11), handoff_env.factory() as db:
        customer = db.get(PurchaseUnit, 42)
        assert customer.tenant_id == 11 and customer.unit_name == CUSTOMER
    with Path(os.environ["HANDOFF_SMOKE_OUTPUT"]).open("x", encoding="utf-8") as output:
        for offset in range(count):
            task_id = (
                handoff_env.context["task_id"]
                if offset == 0
                else _start(handoff_env.workspace)["task_id"]
            )
            context = {**handoff_env.context, "task_id": task_id}
            body = {**handoff_env.body, "idempotency_key": f"smoke-{task_id}"}
            executions.clear()
            first = _commit(handoff_env, body=body, context=context)
            assert first["success"] is True, first
            drop_process_idempotency_memory()
            assert _commit(handoff_env, body=body, context=context) == first
            repo = handoff_env.repository()
            parent, child = repo.get(first["parent_run_id"]), repo.get(first["child_run_id"])
            task = repo.get_task(user_id="11", tenant_id="11", task_id=task_id)
            assert task.root_run_id == parent.run_id != child.run_id
            assert {run.run_id for run in repo.list_task_runs(user_id="11", task_id=task_id)} == {
                parent.run_id,
                child.run_id,
            }
            child_context = child.metadata["runtime_context"]
            assert (child_context["parent_run_id"], child_context["parent_task_id"]) == (
                parent.run_id,
                task_id,
            )
            linked = parent.metadata["child_results"][child.run_id]
            assert linked["status"] == child.status == first["execution_status"] == "completed"
            assert linked["final_output"] == child.final_output == first["result"]["final_output"]
            (call,) = child.tool_calls
            (step,) = child.steps
            assert executions == [(call.step_id, "business_db", "read")]
            assert (call.tool_id, call.action, call.step_id) == (
                "business_db",
                "read",
                step.step_id,
            )
            assert call.status == step.status == "completed"
            (row,) = step.output["data"]
            assert (row["id"], row["customer_name"]) == (customer.id, customer.unit_name)
            assert first["tenant_id"] == str(customer.tenant_id)
            receipt = {
                "source_sha": sha,
                "round": start + offset,
                "task_id": task_id,
                "parent_id": parent.run_id,
                "child_id": child.run_id,
                "call_id": call.call_id,
                "step_id": call.step_id,
                "tool": "business_db.read",
                "execution_count": len(executions),
                "customer_id": row["id"],
                "customer_name": row["customer_name"],
                "replay_equal": True,
            }
            output.write(json.dumps(receipt, ensure_ascii=False) + "\n")
            output.flush()


@pytest.mark.parametrize(
    "damage", ["missing", "duplicate_id", "wrong_sha", "replayed", "wrong_customer"]
)
def test_summary_rejects_incomplete_or_mismatched_receipts(tmp_path, damage):
    sha = "a" * 40
    rows = [
        {
            "source_sha": sha,
            "round": i,
            "task_id": f"task-{i}",
            "parent_id": f"parent-{i}",
            "child_id": f"child-{i}",
            "call_id": f"call-{i}",
            "step_id": f"step-{i}",
            "tool": "business_db.read",
            "execution_count": 1,
            "customer_id": 42,
            "customer_name": CUSTOMER,
            "replay_equal": True,
        }
        for i in range(2)
    ]
    path = tmp_path / "batch.jsonl"

    def write():
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    write()
    assert verify_receipts(tmp_path, sha, rounds=2) == 2
    if damage == "missing":
        rows.pop()
    elif damage == "duplicate_id":
        rows[1]["child_id"] = rows[0]["child_id"]
    elif damage == "wrong_sha":
        rows[1]["source_sha"] = "b" * 40
    elif damage == "replayed":
        rows[1]["execution_count"] = 2
    else:
        rows[1]["customer_name"] = "different customer"
    write()
    with pytest.raises(ValueError):
        verify_receipts(tmp_path, sha, rounds=2)
