"""Candidate scope reads preserve legacy authority without hydrating unrelated runs."""

import json
from collections import Counter

from sqlalchemy import insert

from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.db.models.agent import AgentRunRecord
from tests.fixtures.task_admission import admission_sessions as admission_sessions


def record(task, *, user="owner", tenant="tenant", mod="allowed", nonfinite=False):
    run = AgentRun(user_id=user, message="synthetic scope")
    run.metadata = {
        "task_context": {"task_id": task},
        "runtime_context": {
            "tenant_id": tenant,
            "_mod_authorization": {"mod_id": mod},
        },
    }
    if nonfinite:
        run.final_output["legacy"] = float("nan")
    return {
        "run_id": run.run_id,
        "user_id": run.user_id,
        "status": run.status,
        "message": run.message,
        "payload_json": json.dumps(run.to_dict()),
        "created_at": run.created_at,
        "updated_at": run.updated_at,
    }


def create_records(factory, rows):
    repo = SQLAlchemyAgentRunRepository(session_factory=factory)
    with repo.transaction() as db:
        db.execute(insert(AgentRunRecord), rows)
    return repo


def normalized(value):
    return {task: Counter(scopes) for task, scopes in value.items()}


def test_candidate_scope_does_not_hydrate_unrelated_history(admission_sessions, monkeypatch):
    rows = [record(f"unrelated-{i}") for i in range(220)]
    selected = [
        record("selected", mod="old-denied"),
        record("selected"),
        record("selected", tenant="another-tenant"),
    ]
    rows.extend([*selected, record("selected", user="another-user")])
    repo = create_records(admission_sessions, rows)
    original = repo._record_to_run
    hydrated = []

    def tracked(row):
        hydrated.append(row.run_id)
        return original(row)

    monkeypatch.setattr(repo, "_record_to_run", tracked)
    assert normalized(repo.list_run_scopes(user_id="owner", task_ids={"selected"})) == {
        "selected": Counter(
            [
                ("owner", "tenant", "old-denied"),
                ("owner", "tenant", "allowed"),
                ("owner", "another-tenant", "allowed"),
            ]
        ),
    }
    assert set(hydrated) <= {row["run_id"] for row in selected}
    assert len(hydrated) <= len(selected)


def test_candidate_scopes_keep_the_original_legacy_mapper(admission_sessions):
    ids = [
        "text",
        'quote"slash\\雪',
        "nul\x00value",
        42,
        True,
        1e-8,
        10**30,
        [42],
        {"key": 1},
        "",
        None,
        0,
        False,
    ]
    if admission_sessions.kw["bind"].dialect.name == "postgresql":
        # PostgreSQL previously compared candidate IDs only in Python. SQLite's
        # existing bound-text path cannot encode an isolated surrogate.
        ids.append("surrogate\ud800")
    rows = [record(task, mod=f"binding-{i}") for i, task in enumerate(ids)]
    rows.append(record("nonfinite", mod="old-denied", nonfinite=True))
    malformed = record("broken")
    malformed["payload_json"] = "{"
    mismatched = record("wrong-record")
    mismatched["run_id"] = "different-persisted-identity"
    rows.extend([malformed, mismatched, record("text", user="another-user")])
    repo = create_records(admission_sessions, rows)
    expected = repo.list_run_scopes(user_id="owner")
    wanted = {str(item or "") for item in ids}
    for task in wanted | {"nonfinite", "broken", "wrong-record", "missing"}:
        assert normalized(repo.list_run_scopes(user_id="owner", task_ids={task})) == normalized(
            {task: expected[task]} if task in expected else {}
        )
    assert repo.list_run_scopes(user_id="owner", task_ids=set()) == {}
    assert repo.list_run_scopes(user_id="missing-owner", task_ids=set(expected)) == {}


def test_candidate_scopes_read_new_committed_attempt_without_cached_authority(admission_sessions):
    first = record("selected")
    repo = create_records(admission_sessions, [first])
    assert repo.list_run_scopes(user_id="owner", task_ids={"selected"}) == {
        "selected": [("owner", "tenant", "allowed")],
    }
    denied = record("selected", mod="new-denied")
    with admission_sessions.begin() as db:
        db.execute(insert(AgentRunRecord), [denied])
    assert normalized(repo.list_run_scopes(user_id="owner", task_ids={"selected"})) == {
        "selected": Counter([("owner", "tenant", "allowed"), ("owner", "tenant", "new-denied")]),
    }
