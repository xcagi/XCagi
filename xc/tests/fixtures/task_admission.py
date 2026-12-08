"""Real task admission repositories and isolated SQL sessions shared by application tests."""

import os
import uuid
import weakref
from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.application.agent_orchestrator.orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.run_repository import set_agent_run_repository_for_tests
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_repository import (
    set_task_execution_repository_for_tests,
)
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor


@pytest.fixture(params=["sqlite", "postgres"])
def admission_sessions(request, tmp_path):
    from app.application.agent_orchestrator import task_execution_repository as task_queues

    with ExitStack() as resources, pytest.MonkeyPatch.context() as registry:
        # Retained failure tracebacks can keep queues alive after their schema is
        # dropped. Restore discovery before disposing this test's database.
        registry.setattr(task_queues, "_OPEN_REPOSITORIES", weakref.WeakSet(), raising=False)
        registry.setattr(task_queues, "_task_execution_repository", None)
        if request.param == "postgres":
            url = os.environ.get("XCAGI_TEST_AGENT_POSTGRES_URL")
            if not url:
                pytest.skip("requires CI PostgreSQL service")
            admin = create_engine(url)
            resources.callback(admin.dispose)
            schema = "task_admission_" + uuid.uuid4().hex
            with admin.begin() as db:
                db.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

            def drop_schema():
                with admin.begin() as db:
                    db.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')

            resources.callback(drop_schema)
            # Worker processes open independent connections using the published URL.
            # Include the isolation schema in that same URL.
            engine = create_engine(
                make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
            )
        else:
            engine = create_engine(f"sqlite:///{tmp_path / 'admission.db'}")
        resources.callback(engine.dispose)
        yield sessionmaker(bind=engine)


@pytest.fixture
def admission_env(trusted_actor, monkeypatch):
    actor = trusted_actor(user_id=71, tenant_id=7, permissions=["tool.finance.ledger_query"])
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    set_agent_run_repository_for_tests(repository)
    set_task_execution_repository_for_tests(queue)
    invocations = []

    def execute_in_process(self, step, *, runtime_context, deadline_monotonic):
        invocations.append((step.tool_id, step.action, runtime_context["run_id"]))
        return self.execute(step, runtime_context=runtime_context)

    monkeypatch.setattr(AgentToolExecutor, "execute_with_deadline", execute_in_process)
    try:
        yield SimpleNamespace(
            actor=actor,
            repository=repository,
            runner=AgentOrchestrator(repository=repository),
            queue=queue,
            invocations=invocations,
        )
    finally:
        set_agent_run_repository_for_tests(None)
        set_task_execution_repository_for_tests(None)


@pytest.fixture
def unknown_postgres_insert_count(monkeypatch):
    """Exercise admission when the PostgreSQL driver cannot report an INSERT row count."""
    from sqlalchemy.dialects.postgresql import Insert
    from sqlalchemy.orm import Session

    original_execute = Session.execute

    def execute_with_unknown_rowcount(db, statement, *args, **kwargs):
        result = original_execute(db, statement, *args, **kwargs)
        if isinstance(statement, Insert) and statement.table.name == "agent_tasks":
            # Preserve real PostgreSQL rows/transactions while ensuring no
            # caller depends on its optional INSERT rowcount. SQLite is unchanged.
            result.rowcount = -1
        return result

    monkeypatch.setattr(Session, "execute", execute_with_unknown_rowcount)
