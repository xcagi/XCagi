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
from scripts.dev.verify_handoff_smoke import ROUNDS_PER_SHARD, verify_receipts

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
                "run_id": int(os.environ["GITHUB_RUN_ID"]),
                "run_attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
                "shard": int(os.environ["SHARD"]),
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


def _sample_receipt(i, attempt, sha):
    return {
        "source_sha": sha,
        "round": i,
        "run_id": 91,
        "run_attempt": attempt,
        "shard": i // ROUNDS_PER_SHARD,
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


@pytest.mark.parametrize(
    "damage", ["missing", "duplicate_id", "wrong_sha", "replayed", "wrong_customer"]
)
def test_summary_rejects_incomplete_or_mismatched_receipts(tmp_path, damage):
    sha = "a" * 40
    rows = [_sample_receipt(i, 1, sha) for i in range(2)]
    artifact = tmp_path / f"handoff-{sha}-91-1-0"
    artifact.mkdir()
    path = artifact / "batch.jsonl"

    def write():
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    write()
    assert verify_receipts(tmp_path, sha, 91, 1, rounds=2) == 2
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
        verify_receipts(tmp_path, sha, 91, 1, rounds=2)


@pytest.mark.parametrize(
    "damage", ["duplicate_execution_count", "float_customer_id", "blank_task_id", "blank_step_id"]
)
def test_summary_rejects_ambiguous_or_untyped_receipts(tmp_path, damage):
    sha = "a" * 40
    row = _sample_receipt(0, 1, sha)
    artifact = tmp_path / f"handoff-{sha}-91-1-0"
    artifact.mkdir()
    path = artifact / "batch.jsonl"
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert verify_receipts(tmp_path, sha, 91, 1, rounds=1) == 1
    if damage == "float_customer_id":
        row["customer_id"] = 42.0
    elif damage == "blank_task_id":
        row["task_id"] = "   "
    elif damage == "blank_step_id":
        row["step_id"] = "   "
    payload = json.dumps(row)
    if damage == "duplicate_execution_count":
        payload = payload.replace('"execution_count": 1', '"execution_count": 2, "execution_count": 1')
    path.write_text(payload + "\n", encoding="utf-8")
    output = tmp_path / "verified.jsonl"
    with pytest.raises(ValueError):
        verify_receipts(tmp_path, sha, 91, 1, rounds=1, output=output)
    assert not output.exists()


@pytest.mark.parametrize(
    "damage",
    [
        None,
        "partial_new_shard",
        "missing_shard",
        "foreign_archive",
        "wrong_run",
        "wrong_attempt",
        "wrong_shard",
        "future_attempt",
    ],
)
def test_partial_rerun_uses_latest_complete_shards_from_one_workflow(tmp_path, damage):
    sha = "b" * 40
    raw = tmp_path / "download"
    raw.mkdir()
    rounds = ROUNDS_PER_SHARD + 2

    def batch(attempt, shard, rows):
        archive = raw / f"handoff-{sha}-91-{attempt}-{shard}"
        archive.mkdir()
        (archive / "batch.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    batch(1, 0, [_sample_receipt(i, 1, sha) for i in range(ROUNDS_PER_SHARD)])
    batch(1, 1, [_sample_receipt(i, 1, sha) for i in range(ROUNDS_PER_SHARD, rounds)])
    retried = [_sample_receipt(i, 2, sha) for i in range(ROUNDS_PER_SHARD, rounds)]
    if damage == "partial_new_shard":
        retried.pop()  # The older complete shard must not fill this gap.
    elif damage == "wrong_run":
        retried[0]["run_id"] += 1
    elif damage == "wrong_attempt":
        retried[0]["run_attempt"] = 1
    elif damage == "wrong_shard":
        retried[0]["shard"] = 0
    batch(3 if damage == "future_attempt" else 2, 1, retried)
    retained = raw / f"handoff-{sha}-91-1-0"
    if damage == "missing_shard":
        retained.rename(tmp_path / "outside-download")
    elif damage == "foreign_archive":
        retained.rename(raw / f"handoff-{sha}-99-1-0")
    output = tmp_path / "verified.jsonl"
    if damage:
        with pytest.raises(ValueError):
            verify_receipts(raw, sha, 91, 2, rounds=rounds, output=output)
        assert not output.exists()
    else:
        for attempt in (2, 3):  # A reconcile-only rerun produces no new shard archives.
            verified = tmp_path / f"verified-{attempt}.jsonl"
            assert verify_receipts(raw, sha, 91, attempt, rounds=rounds, output=verified) == rounds
            rows = [json.loads(line) for line in verified.read_text(encoding="utf-8").splitlines()]
            assert rows == [_sample_receipt(i, 1, sha) for i in range(ROUNDS_PER_SHARD)] + retried
