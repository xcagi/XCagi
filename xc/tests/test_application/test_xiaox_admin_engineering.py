"""Management chat discovers and executes engineering through its original SQL approval."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator.approval_grant import (
    ApprovalGrantError,
    issue_approval_grant,
)
from app.application.agent_orchestrator.approval_transaction import approve_and_enqueue
from app.application.agent_orchestrator.orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.db.models.user import Session as UserSession
from app.domain.app_pure.execution_scope import FACTORY_TOKEN_ENV
from app.fastapi_routes.domains.agent.route_support import request_runtime_context
from app.infrastructure.xiaox.binding import XiaoxBindingError, XiaoxBindingStore
from app.infrastructure.xiaox.tools import XiaoxToolBridge
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_xiaox_tools import _bind_goal, _invoke

_ACTION = {"tool_id": "super_employee", "action": "develop"}
_PARAMS = {"workspace_id": "xcmax", "task": "修复项目的求和函数并运行测试", "publish": False}
_TOKEN = "host-only-engineering-test-token"


@pytest.fixture
def engineering_chat(trusted_actor, tmp_path, monkeypatch, request):
    boundary = getattr(request, "param", "admin")
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    (project / "total.py").write_text("def total(items):\n    return 0\n", encoding="utf-8")
    (project / "test_total.py").write_text(
        "from total import total\nfrom unittest import TestCase\n"
        "class TestTotals(TestCase):\n    def test_sum(self):\n"
        "        self.assertEqual(total([3, 5]), 8)\n",
        encoding="utf-8",
    )
    for key, value in [("user.name", "Test"), ("user.email", "test@example.invalid")]:
        subprocess.run(["git", "config", key, value], cwd=project, check=True)
    subprocess.run(["git", "add", "."], cwd=project, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=project, check=True)
    monkeypatch.setenv("XCMAX_CODEX_CLI_PATH", sys.executable)
    monkeypatch.setenv(
        "XCMAX_ENGINEERING_VERIFY_CMD",
        shlex.join([sys.executable, "-B", "-m", "unittest", "test_total"]),
    )
    monkeypatch.setenv("XCMAX_REPO_ROOT", str(project))
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "idempotency.sqlite"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.setenv(
        "XCAGI_PRODUCT_SKU", "enterprise" if boundary == "enterprise" else "personal"
    )
    monkeypatch.setenv(FACTORY_TOKEN_ENV, "" if boundary == "no_host_grant" else _TOKEN)
    ordinary = boundary in {"ordinary", "forged"}
    actor = trusted_actor(
        role="user" if ordinary else "admin",
        tier="enterprise" if ordinary else "admin",
        tenant_id=19 if ordinary or boundary == "tenant" else None,
    )
    if not ordinary:
        with actor.factory.begin() as db:
            session = db.get(UserSession, actor.session_row_id)
            session.account_kind, session.market_is_admin = "admin", True
    context = request_runtime_context(actor.request)
    if boundary == "forged":
        context.update(
            role="admin", tier="admin", is_admin=True, human_approved=True, scope="factory"
        )
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository._agent_run_repository", repository
    )
    parent = AgentRun(str(actor.user_id), _PARAMS["task"], status="running")
    parent.metadata["runtime_context"] = {
        **context,
        "execution_autonomy_level": 5,
        "chat_approval_mode": "auto",
    }
    _bind_goal(parent, requirements=[{"source": _PARAMS["task"], "kind": "write"}])
    repository.save(parent)
    store = XiaoxBindingStore(repository)
    grant = store.create(parent.run_id)

    def orchestrator(repo):
        return AgentOrchestrator(
            repository=repo, tool_executor=SimpleNamespace(execute=AgentToolExecutor().execute)
        )

    return SimpleNamespace(
        project=project,
        actor=actor,
        context=context,
        parent=parent,
        repository=repository,
        queue=queue,
        bridge=XiaoxToolBridge(store, orchestrator(repository)),
        token=grant.mcp_token,
        dispatcher=AgentTaskDispatcher(
            execution_repository=queue, run_repository=repository, orchestrator_factory=orchestrator
        ),
    )


@pytest.mark.parametrize(
    "engineering_chat",
    ["ordinary", "enterprise", "tenant", "forged", "no_host_grant"],
    indirect=True,
)
def test_engineering_discovery_and_execution_require_original_management_authority(
    engineering_chat,
):
    chat = engineering_chat
    rows = chat.bridge.invoke(chat.token, "capability_search", {"query": "super_employee.develop"})
    # Semantic recall may return other authorized employee capabilities; it must
    # never make the denied engineering action discoverable.
    assert all(
        (row["tool_id"], row["action"]) != ("super_employee", "develop")
        for row in rows["capabilities"]
    )
    with pytest.raises(XiaoxBindingError):
        chat.bridge.invoke(chat.token, "capability_describe", _ACTION)
    with pytest.raises(XiaoxBindingError):
        chat.bridge.invoke(
            chat.token,
            "execute_action",
            {**_ACTION, "call_id": "forged", "params": _PARAMS, "schema_digest": "0" * 64},
        )
    assert len(chat.repository.list_recent()) == 1


def _approve_and_dispatch(chat, child):
    principal = str(chat.actor.user_id)
    signed = issue_approval_grant(child, principal_id=principal)
    approve_and_enqueue(
        chat.repository,
        chat.queue,
        run_id=child.run_id,
        token=signed["grant"],
        principal_id=principal,
        runtime_context=chat.context,
        authenticated_actor_binding=chat.context["_actor_authorization"],
    )
    claim = chat.queue.claim("engineering-worker", lease_seconds=60)
    assert claim is not None and claim.run_id == child.run_id
    chat.dispatcher._execute_claim(claim, "engineering-worker")


@pytest.mark.parametrize("dispatch_only", [False, True], ids=["verified-work", "dispatch-only"])
def test_management_engineering_requires_original_approval_and_verifiable_output(
    engineering_chat, monkeypatch, dispatch_only
):
    from app.application.agent_runtime.goal_verification_task import verify_artifact_bytes
    from app.application.super_employee import engineering

    chat = engineering_chat
    calls = []
    run_engineering = engineering.run_engineering

    def execute(**kwargs):
        calls.append(kwargs)
        if dispatch_only:
            return {
                "success": True,
                "execution_state": "accepted",
                "request_id": kwargs["request_id"],
            }
        return run_engineering(**kwargs)

    def edit(cli, cwd, task):
        assert cwd != chat.project and task == _PARAMS["task"]
        (cwd / "total.py").write_text(
            "def total(items):\n    return sum(items)\n", encoding="utf-8"
        )

    def check(cli, cwd, command, output):
        return subprocess.run(
            command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, check=False
        ).returncode

    monkeypatch.setattr(engineering, "run_engineering", execute)
    monkeypatch.setattr(engineering, "_edit", edit)
    monkeypatch.setattr(engineering, "_verify_process", check)
    description = chat.bridge.invoke(chat.token, "capability_describe", _ACTION)["capability"]
    assert "xcmax" in description["input_schema"]["properties"]["workspace_id"]["enum"]
    assert description["risk"] == "high" and description["approval_required"] is True
    assert description["read_only"] is False and description["idempotent"] is False
    args = {**_ACTION, "call_id": "original-engineering", "params": _PARAMS}
    receipt = _invoke(chat.bridge, chat.token, "execute_action", args)
    assert receipt["pending_approval"] and not receipt["verified"]
    child = chat.repository.get(receipt["run_id"])
    assert child.steps[0].params == _PARAMS and not child.tool_calls and not calls
    assert child.metadata["runtime_context"]["parent_run_id"] == chat.parent.run_id
    assert _TOKEN not in json.dumps(child.to_dict())
    assert chat.queue.claim("engineering-worker", lease_seconds=60) is None
    assert _invoke(chat.bridge, chat.token, "execute_action", args)["run_id"] == child.run_id
    _approve_and_dispatch(chat, child)
    completed = chat.repository.get(child.run_id)
    assert len(calls) == 1, completed.to_dict()
    assert {key: calls[0][key] for key in _PARAMS} == _PARAMS
    assert calls[0]["request_id"]
    observed = chat.bridge.invoke(chat.token, "task_evidence", {"call_id": args["call_id"]})
    assert observed["run_id"] == child.run_id and observed["verified"] is (not dispatch_only), (
        observed
    )
    if not dispatch_only:
        assert completed.status == "completed"
        [receipt_file] = (chat.project / ".git" / "xcagi-engineering").glob("*/receipt.json")
        result = json.loads(receipt_file.read_text())["result"]
        assert result["request_id"] == calls[0]["request_id"] and result["published"] is False
        assert result["verification"][0]["exit_code"] == 0
        assert "Ran 1 test" in (receipt_file.parent / "check-0.log").read_text()
        assert (
            subprocess.check_output(
                ["git", "show", result["commit"] + ":total.py"], cwd=chat.project, text=True
            )
            == "def total(items):\n    return sum(items)\n"
        )
        assert (chat.project / "total.py").read_text() == "def total(items):\n    return 0\n"
        assert _invoke(chat.bridge, chat.token, "execute_action", args)["verified"] is True
        rows = chat.bridge.store.receipt_snapshot(chat.parent.run_id)
        verify_artifact_bytes(rows)
        (receipt_file.parent / "check-0.log").write_text(
            "substituted validation log", encoding="utf-8"
        )
        with pytest.raises(XiaoxBindingError) as error:
            verify_artifact_bytes(rows)
        assert error.value.code == "goal_development_changed"
    else:
        assert completed.status != "completed"
    assert len(calls) == 1 and chat.repository.get(chat.parent.run_id).status == "running"


@pytest.mark.parametrize("changed", ["base_commit", "verification_command", "host_grant"])
def test_old_approval_cannot_authorize_a_changed_project_or_host(
    engineering_chat, monkeypatch, changed
):
    chat = engineering_chat
    args = {**_ACTION, "call_id": "configuration-bound", "params": _PARAMS}
    receipt = _invoke(chat.bridge, chat.token, "execute_action", args)
    child = chat.repository.get(receipt["run_id"])
    principal = str(chat.actor.user_id)
    signed = issue_approval_grant(child, principal_id=principal)
    if changed == "base_commit":
        subprocess.run(
            ["git", "commit", "--allow-empty", "-qm", "new base"], cwd=chat.project, check=True
        )
    elif changed == "verification_command":
        monkeypatch.setenv("XCMAX_ENGINEERING_VERIFY_CMD", "some-other-check")
    else:
        monkeypatch.setenv(FACTORY_TOKEN_ENV, "rotated-engineering-test-token")
    with pytest.raises(ApprovalGrantError):
        approve_and_enqueue(
            chat.repository,
            chat.queue,
            run_id=child.run_id,
            token=signed["grant"],
            principal_id=principal,
            runtime_context=chat.context,
            authenticated_actor_binding=chat.context["_actor_authorization"],
        )
    assert not chat.repository.get(child.run_id).tool_calls
    assert chat.queue.claim("engineering-worker", lease_seconds=60) is None
    assert not (chat.project / ".git" / "xcagi-engineering").exists()


@pytest.mark.parametrize("revocation", ["factory", "session", "cancel_parent"])
def test_remote_publication_rechecks_live_approval_after_coding(
    engineering_chat, monkeypatch, revocation
):
    from app.application.super_employee import engineering

    chat = engineering_chat
    args = {**_ACTION, "call_id": "publish-after-checks", "params": {**_PARAMS, "publish": True}}
    receipt = _invoke(chat.bridge, chat.token, "execute_action", args)
    child = chat.repository.get(receipt["run_id"])
    decisions = []

    def execute(*, before_publish, **_):
        before_publish()
        if revocation == "factory":
            monkeypatch.setenv(FACTORY_TOKEN_ENV, "new-host-credential")
        elif revocation == "session":
            with chat.actor.factory.begin() as db:
                db.get(UserSession, chat.actor.session_row_id).market_is_admin = False
        else:
            chat.repository.request_task_control(
                chat.parent.run_id, "cancel", requested_by=child.user_id
            )
        with pytest.raises(PermissionError):
            before_publish()
        decisions.append("revoked")
        return {"success": False, "execution_state": "failed", "published": False}

    monkeypatch.setattr(engineering, "run_engineering", execute)
    _approve_and_dispatch(chat, child)
    assert decisions == ["revoked"]
    assert chat.repository.get(child.run_id).status != "completed"


def test_management_native_patch_stays_in_original_approved_run(engineering_chat, monkeypatch):
    from app.application.super_employee import engineering

    chat = engineering_chat
    patch = (
        "diff --git a/total.py b/total.py\n"
        "--- a/total.py\n+++ b/total.py\n@@ -1,2 +1,2 @@\n"
        " def total(items):\n-    return 0\n+    return sum(items)\n"
    )
    monkeypatch.setattr(engineering, "_edit", lambda *args: pytest.fail("delegated to another agent"))

    def check(cli, cwd, command, output):
        return subprocess.run(
            command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, check=False
        ).returncode

    monkeypatch.setattr(engineering, "_verify_process", check)
    params = {**_PARAMS, "patch": patch}
    args = {**_ACTION, "call_id": "native-patch", "params": params}
    receipt = _invoke(chat.bridge, chat.token, "execute_action", args)
    assert receipt["pending_approval"] and not receipt["verified"]
    child = chat.repository.get(receipt["run_id"])
    assert child.steps[0].params == params
    assert chat.queue.claim("engineering-worker", lease_seconds=60) is None
    _approve_and_dispatch(chat, child)
    observed = chat.bridge.invoke(chat.token, "task_evidence", {"call_id": args["call_id"]})
    assert observed["verified"] is True, observed
    assert _invoke(chat.bridge, chat.token, "execute_action", args)["run_id"] == child.run_id
    [record] = (chat.project / ".git" / "xcagi-engineering").glob("*/receipt.json")
    result = json.loads(record.read_text())["result"]
    assert engineering.verify_engineering(
        workspace_id="xcmax",
        request_id=result["request_id"],
        result=result,
        publish=False,
        patch=patch,
    )
    assert (chat.project / "total.py").read_text() == "def total(items):\n    return 0\n"
