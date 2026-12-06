"""Recovery must retain the scope recorded by the original authenticated task."""

import pytest

from app.application.agent_orchestrator.run_lifecycle import continuation_conversation_error
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.task_conversation_store import task_conversation_store
from app.infrastructure.auth.agent_mod_scope import agent_mod_execution_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def frozen_conversation(trusted_actor):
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
    run.metadata["runtime_context"] = dict(context)
    SQLAlchemyAgentRunRepository(session_factory=actor.factory).save(run)
    reopened = SQLAlchemyAgentRunRepository(session_factory=actor.factory).get(run.run_id)
    assert reopened.metadata["runtime_context"]["session_id"] == context["session_id"]
    return reopened, context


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


def test_malformed_persisted_context_is_not_treated_as_unscoped(frozen_conversation, monkeypatch):
    run, context = frozen_conversation
    run.metadata["runtime_context"] = []

    def must_not_open(*args, **kwargs):
        pytest.fail("a malformed original context cannot select a history store")

    monkeypatch.setattr("app.db.session.get_db", must_not_open)
    assert "原任务冻结的会话范围无法读取" in continuation_conversation_error(run, context)
