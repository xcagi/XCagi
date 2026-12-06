"""Exercise terminal feedback, explicit review and next-session goal admission on disk."""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

from app.application import user_memory_vector_app_service as vectors
from app.application.agent_orchestrator.run_knowledge import RunKnowledge
from app.application.agent_orchestrator.run_models import AgentRun, AgentStep
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_runtime.goal_admission import prepare_runtime_goal
from app.application.agent_task_context import scoped_personal_memory_id
from app.application.tools.workflow_tools.dispatch import execute_registered_workflow_tool
from app.db.models.purchase_unit import PurchaseUnit
from app.db.models.user import Session, User
from app.domain.shared_services import user_memory_service as memories
from app.infrastructure.persistence.user_memory_vector_store import SQLiteUserMemoryVectorStore
from app.infrastructure.tenant_scope import tenant_scope
from app.utils.json_safe import json_safe
from tests.fixtures.backend_ci_isolation import bind_official_customer_readback
from tests.fixtures.backend_ci_isolation import (
    official_customer_readback as official_customer_readback,
)
from tests.fixtures.backend_ci_isolation import (
    trusted_actor as trusted_actor,
)


def _open_memory_stores(monkeypatch, directory):
    monkeypatch.setattr(memories, "_user_memory_service", None)
    monkeypatch.setattr(memories.UserMemoryStore, "_instance", None)
    monkeypatch.setattr(memories.UserMemoryService, "_instance", None)
    store = SQLiteUserMemoryVectorStore(str(directory / "vectors.sqlite"))
    monkeypatch.setattr(vectors, "_user_memory_vector_ingest_service", None)
    monkeypatch.setattr(vectors, "_user_memory_rag_service", None)
    monkeypatch.setattr(vectors, "get_user_memory_vector_store", lambda: store)
    return memories.get_user_memory_service()


def _context(actor, conversation):
    return {**actor.context, "session_id": conversation, "conversation_id": conversation}


def _recall(actor, conversation):
    context = _context(actor, conversation)
    run = AgentRun(
        user_id=str(actor.user_id), message="customers.query", metadata={"runtime_context": context}
    )
    goal = prepare_runtime_goal(SimpleNamespace(run=run, context=context))
    return goal.contract["request"]["context_evidence"]


def _confirm(actor, memory_id):
    return execute_registered_workflow_tool(
        "memory_v2", "confirm", {"memory_id": memory_id, "_runtime_context": actor.context}
    )


def test_reviewed_terminal_feedback_is_recalled_only_in_its_authorized_scope(
    monkeypatch, tmp_path, trusted_actor, official_customer_readback
):
    actor, _schema, _initial_result = official_customer_readback
    request_marker = "ORIGINAL-CHAT-ONLY-2219"
    contact_marker = "ERP-CONTACT-ONLY-6441"
    with tenant_scope(actor.tenant_id):
        with actor.factory.begin() as db:
            customer = db.query(PurchaseUnit).filter_by(unit_name="resolved").one()
            customer.contact_person = contact_marker
        result = json_safe(
            execute_registered_workflow_tool(
                "customers", "query", {"keyword": "resolved", "_runtime_context": actor.context}
            )
        )
    assert result["success"] and result["data"][0]["contact_person"] == contact_marker

    monkeypatch.setenv("XCAGI_AGENT_RUNTIME_HOOKS", "1")
    monkeypatch.setenv("XCAGI_MEMORY_CAPTURE", "1")
    monkeypatch.setenv("XCAGI_USER_MEMORY_JSON_PATH", str(tmp_path / "authority.json"))
    monkeypatch.setenv("XCAGI_LONG_TERM_MEMORY_BACKEND", "legacy")
    monkeypatch.setenv("FHD_EMBEDDING_MODE", "hash")
    monkeypatch.setenv("XCAGI_MEMORY_RAG_MIN_SCORE", "0")
    service = _open_memory_stores(monkeypatch, tmp_path)
    context = _context(actor, "original-chat")
    owner = scoped_personal_memory_id(context)
    repo = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    step = AgentStep(node_id="customers", tool_id="customers", action="query", attempt_count=1)
    run = AgentRun(
        user_id=str(actor.user_id), message=f"查询客户 resolved {request_marker}", steps=[step]
    )
    run.metadata["runtime_context"] = context
    run.metadata["task_context"] = {"task_id": "terminal-query", "root_run_id": run.run_id}
    bind_official_customer_readback(run, step, actor, result, verified=True)
    run.final_output = {
        "node_outputs": {
            step.node_id: {**step.output, "summary": result["data"][0]["contact_person"]}
        }
    }
    run.status = "completed"
    saved = repo.save(run)
    assert request_marker in saved.message
    assert RunKnowledge.run_outcome_summary(saved) == contact_marker

    # Replay the original terminal SQL row twice to simulate a lost acknowledgement.
    knowledge = RunKnowledge(repo)
    for _ in range(2):
        committed = repo.get(run.run_id)
        knowledge.remember_run_outcome_for(committed)
        feedback = committed.metadata["memory_feedback"]
        assert feedback["memory_status"] == "pending"
        assert feedback["remembered"] is False
    with closing(sqlite3.connect(tmp_path / "vectors.sqlite")) as db:
        assert db.execute("SELECT count(*) FROM user_memory_vector_chunks").fetchone() == (0,)
    memory_id = feedback["memory_id"]
    (candidate,) = service.list_memories(owner)
    assert candidate["memory_id"] == memory_id
    assert candidate["value"] == {
        "actions": ["customers.query"],
        "status": "completed",
        "verification_status": "verified",
    }
    assert any(item.get("feedback_id") == feedback["feedback_id"] for item in candidate["evidence"])
    assert committed.metadata["task_context"]["task_id"] == feedback["task_id"]
    for marker in (request_marker, contact_marker):
        assert marker not in json.dumps(candidate)
    next_actor = trusted_actor(user_id=actor.user_id, tenant_id=actor.tenant_id)
    assert next_actor.session_id != actor.session_id
    assert _recall(next_actor, "before-review") == []

    other = trusted_actor(user_id=actor.user_id + 1, tenant_id=actor.tenant_id)
    assert _confirm(other, memory_id)["success"] is False
    confirmation = _confirm(next_actor, memory_id)
    assert confirmation["success"] and confirmation["memory"]["status"] == "active"
    assert confirmation["projection"]["user_vector"] == "current"

    # Rebuild both stores from disk and admit a new chat after restart.
    _open_memory_stores(monkeypatch, tmp_path)
    replayed = repo.get(run.run_id)
    knowledge.remember_run_outcome_for(replayed)
    receipt = replayed.metadata["memory_feedback"]
    assert (receipt["memory_status"], receipt["memory_id"], receipt["remembered"]) == (
        "active",
        memory_id,
        True,
    )
    with closing(sqlite3.connect(tmp_path / "vectors.sqlite")) as db:
        vector_rows = db.execute(
            "SELECT index_id, content, metadata FROM user_memory_vector_chunks"
        ).fetchall()
    assert [row[0] for row in vector_rows] == [owner]
    evidence = {entry["source"]: entry for entry in _recall(next_actor, "after-restart")}
    assert evidence["memory_v2"]["owner_id"] == owner
    assert evidence["user_memory_rag"]["owner_id"] == owner
    hits = evidence["user_memory_rag"]["hits"]
    assert [hit["metadata"]["source_memory_id"] for hit in hits] == [memory_id]
    assert "customers.query" in hits[0]["content"]
    authority_file = (tmp_path / "authority.json").read_text(encoding="utf-8")
    for marker in (request_marker, contact_marker):
        assert marker not in authority_file
        assert marker not in json.dumps(vector_rows)
        assert marker not in json.dumps(evidence)

    assert _recall(other, "other-user") == []
    other_mod = trusted_actor(user_id=actor.user_id, tenant_id=actor.tenant_id, mod_id="finance")
    assert _recall(other_mod, "other-mod") == []
    with actor.factory.begin() as db:
        db.delete(db.get(Session, next_actor.session_row_id))
    assert _recall(next_actor, "after-revocation") == []
    with actor.factory.begin() as db:
        db.get(User, actor.user_id).tenant_id = actor.tenant_id + 1
    moved = trusted_actor(user_id=actor.user_id, tenant_id=actor.tenant_id + 1)
    assert _recall(moved, "changed-tenant") == []
