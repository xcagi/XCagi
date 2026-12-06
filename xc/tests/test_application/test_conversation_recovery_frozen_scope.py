"""Recovery must retain the scope recorded by the original authenticated task."""

import pytest

from app.application.agent_orchestrator.run_lifecycle import continuation_conversation_error
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.task_conversation_store import task_conversation_store
from app.infrastructure.auth.agent_mod_scope import agent_mod_execution_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def frozen_conversation(trusted_actor, request):
    actor = trusted_actor(role="admin", mod_id="private-a")
    context = {
        **actor.context,
        "local_user_id": actor.user_id,
        "session_id": "owned-conversation",
        "conversation_id": "owned-conversation",
        "_conversation_revision": 0,
    }
    with agent_mod_execution_scope(actor.principal.mod_authorization):
        task_conversation_store.save_message(
            session_id=context["session_id"], user_id=actor.user_id, role="user", content="own note"
        )
    run = AgentRun(user_id=str(actor.user_id), message="resume", status="blocked")
    original = getattr(request, "param", {})
    if isinstance(original, dict):
        original = {**context, **original}
    run.metadata["runtime_context"] = original
    SQLAlchemyAgentRunRepository(session_factory=actor.factory).save(run)
    reopened = SQLAlchemyAgentRunRepository(session_factory=actor.factory).get(run.run_id)
    assert reopened.metadata["runtime_context"] == original
    return reopened, context


@pytest.mark.parametrize(
    "frozen_conversation",
    [{}, {"session_id": None}, {"conversation_id": None}],
    indirect=True,
    ids=["both-aliases", "conversation-only", "session-only"],
)
def test_recovery_accepts_the_original_persisted_scope(frozen_conversation):
    run, context = frozen_conversation
    assert continuation_conversation_error(run, context) == ""


@pytest.mark.parametrize("field", ["tenant", "mod", "session", "revision"])
def test_frozen_scope_changes_are_rejected_before_history_lookup(
    frozen_conversation, monkeypatch, field
):
    run, context = frozen_conversation
    different = {
        "tenant": {"tenant_id": "other-tenant"},
        "mod": {"mod_id": "", "active_mod_id": ""},
        "session": {"session_id": "another-session", "conversation_id": "another-session"},
        "revision": {"_conversation_revision": 1},
    }[field]

    def must_not_open(*args, **kwargs):
        pytest.fail("a different persisted scope must be rejected before opening history")

    monkeypatch.setattr("app.db.session.get_db", must_not_open)
    assert "原任务冻结的会话范围" in continuation_conversation_error(run, {**context, **different})


@pytest.mark.parametrize(
    "frozen_conversation",
    [[], {"conversation_id": "conflicting-original-alias"}],
    indirect=True,
    ids=["invalid-shape", "inconsistent-session-aliases"],
)
def test_malformed_persisted_context_is_not_treated_as_unscoped(frozen_conversation, monkeypatch):
    run, context = frozen_conversation

    def must_not_open(*args, **kwargs):
        pytest.fail("a malformed original context cannot select a history store")

    monkeypatch.setattr("app.db.session.get_db", must_not_open)
    assert "原任务冻结的会话范围" in continuation_conversation_error(run, context)
