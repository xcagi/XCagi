"""Publish authored Word drafts and revisions through the original action, SQL and HTTP."""

from __future__ import annotations

import hashlib
import time
from io import BytesIO
from types import SimpleNamespace

import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator import set_agent_run_repository_for_tests
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_sql_repository import (
    SQLAlchemyAgentRunRepository,
)
from app.application.task_conversation_store import TaskConversationStore
from app.domain.office_draft import DRAFT, OFFICE_ACTION
from app.domain.task_lifecycle.agent_runtime_contract import (
    build_goal_contract,
    canonical_digest,
)
from app.domain.task_lifecycle.replanning import pin_planning_instructions
from app.fastapi_routes.domains.agent.artifact_routes import router
from app.infrastructure.tenant_scope import tenant_scope
from app.infrastructure.xiaox.binding import XiaoxBindingStore
from app.infrastructure.xiaox.queued_runtime import (
    admit_runtime_request,
    stage_queued_request,
)
from app.infrastructure.xiaox.receipts import intermediate_artifacts, published_drafts
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_goal_review import original_goal_runtime_config
from tests.fixtures.xiaox_http_runtime import inventory_route, settle_original_goal
from tests.fixtures.xiaox_workbook_runtime import approved_native_actions


@pytest.fixture
def office(trusted_actor, monkeypatch, tmp_path):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "workspace"))
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv(
        "XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "idempotency.sqlite")
    )
    actor = trusted_actor(permissions=["tool.generate_office_document.execute"])
    brief = "为组内复盘撰写议程草稿，按反馈修订，最后交付正式文档"
    session, turn = "office-draft-conversation", "first-agenda"
    with tenant_scope(actor.tenant_id):
        TaskConversationStore().save_message(
            session_id=session, user_id=actor.user_id, role="user", content=brief
        )
    parent = AgentRun(str(actor.user_id), brief, status="running")
    parent.metadata.update(
        runtime_type="xiaox",
        runtime_context={
            **actor.context,
            "execution_autonomy_level": 3,
            "local_user_id": actor.user_id,
            "session_id": session,
            "conversation_id": session,
            "turn_id": turn,
            "_conversation_revision": 0,
        },
    )
    contract = build_goal_contract(parent)
    parent.metadata.update(
        runtime_goal_contract=contract, runtime_goal_digest=contract["digest"]
    )
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    repository.save(parent)
    store = XiaoxBindingStore(repository)
    runtime = original_goal_runtime_config(tmp_path / "runtime")
    runtime.runtime_config.update(inventory_route().runtime_identity())
    grant = store.create(parent.run_id, runtime_config=runtime.runtime_config)
    key = canonical_digest({"turn_id": turn, "owner": parent.user_id})

    def register(run, metadata):
        pin_planning_instructions(
            run,
            "Review this original task using its current host receipts.",
            source_sha=None,
            strategy_sha256=None,
        )
        admit_runtime_request(run, key, "original", turn)
        stage_queued_request(run, key, {})
        run.status = "running"
        run.metadata["_xiaox_system_prompt"] = "继续原任务"
        metadata["deadline_at"] = time.time() + runtime.config.turn_timeout_seconds

    store.update(parent.run_id, register)
    settle_original_goal(store, grant, [{"source": brief, "kind": "write"}])
    _, queue, invoke, approve = approved_native_actions(repository, store, actor, grant)
    set_agent_run_repository_for_tests(repository)
    try:
        yield SimpleNamespace(
            actor=actor,
            goal_runtime=runtime,
            parent=parent,
            repository=repository,
            store=store,
            queue=queue,
            invoke=invoke,
            approve=approve,
            key=key,
            turn=turn,
            session=session,
        )
    finally:
        set_agent_run_repository_for_tests(None)


def proposal(paragraphs, previous=None):
    return {
        "user_request": "撰写复盘议程",
        "output_format": "docx",
        DRAFT: {
            "title": "每周复盘会议议程",
            "paragraphs": paragraphs,
            "previous_version": previous,
        },
    }


def publish(state, call_id, params, *, inspect_pending=None):
    receipt = state.invoke(call_id, params, *OFFICE_ACTION)
    assert receipt.get("pending_approval"), receipt
    child = state.repository.get(receipt["run_id"])
    import json

    from app.fastapi_routes.domains.agent.route_support import public_run_dict

    prompt = public_run_dict(
        child, read_run=state.repository.get, principal=state.actor.principal
    )["steps"][0]["description"]
    assert all(text in prompt for text in params[DRAFT]["paragraphs"])
    assert params[DRAFT]["paragraphs"][0] not in json.dumps(
        public_run_dict(child, read_run=state.repository.get), ensure_ascii=False
    )

    if params[DRAFT]["previous_version"]:
        assert params[DRAFT]["previous_version"]["sha256"] in prompt
    if inspect_pending is not None:
        inspect_pending(child)
    child = state.approve(receipt)
    rows = state.store.receipt_snapshot(state.parent.run_id)
    verified = next(
        row["receipt"] for row in rows if row["child_run_id"] == child.run_id
    )
    assert verified.get("verified"), (
        child.status,
        child.error,
        child.steps[0].error,
        child.steps[0].output,
        verified,
    )
    return child


def test_approved_authored_draft_is_downloadable_without_accepting_the_goal(
    office, trusted_actor
):
    state = office
    paragraphs = [
        "开场五分钟由主持人展示三项本周偏差。",
        "每位负责人带来一项证据，并在会后确认行动负责人与截止时间。",
    ]
    params = proposal(paragraphs)
    from app.fastapi_routes.domains.agent.agent_routes import router as run_router

    app = FastAPI()
    app.include_router(run_router)
    alternate = trusted_actor(
        user_id=state.actor.user_id,
        tenant_id=state.actor.tenant_id,
        permissions=["tool.generate_office_document.execute"],
    )

    def inspect_pending(child):
        url = f"/api/agent/runs/{child.run_id}"
        with TestClient(app, headers=state.actor.headers) as client:
            authorized = client.get(url)
            assert authorized.status_code == 200, authorized.text
            assert all(
                paragraph in authorized.json()["data"]["steps"][0]["description"]
                for paragraph in paragraphs
            )
            assert authorized.json()["approval"]["step_id"] == child.steps[0].step_id
            alternate_view = client.get(url, headers=alternate.headers)
            assert alternate_view.status_code == 200
            assert not alternate_view.json().get("approval")
            from app.application.agent_orchestrator.task_models import task_id_of_run

            task_url = f"/api/agent/tasks/{task_id_of_run(child)}"
            task_card = client.get(task_url)
            assert task_card.status_code == 200, task_card.text
            assert all(
                paragraph
                in task_card.json()["data"]["active_run"]["steps"][0]["description"]
                for paragraph in paragraphs
            )
            task_hidden = client.get(task_url, headers=alternate.headers)
            assert task_hidden.status_code == 200
            assert all(paragraph not in task_hidden.text for paragraph in paragraphs)
            assert all(paragraph not in alternate_view.text for paragraph in paragraphs)
            from app.db.models.permission import Permission, Role

            with state.actor.factory.begin() as db:
                role = db.query(Role).filter_by(name="user").one()
                original_grant = (
                    db.query(Permission)
                    .filter_by(code="tool.generate_office_document.execute")
                    .one()
                )
                role.permissions.remove(original_grant)
            revoked = client.get(url)
            assert revoked.status_code == 200
            assert "approval" not in revoked.json()
            assert all(paragraph not in revoked.text for paragraph in paragraphs)
            with state.actor.factory.begin() as db:
                role = db.query(Role).filter_by(name="user").one()
                role.permissions.append(
                    db.query(Permission)
                    .filter_by(code="tool.generate_office_document.execute")
                    .one()
                )

    child = publish(state, "agenda-draft", params, inspect_pending=inspect_pending)
    with TestClient(app, headers=alternate.headers) as client:
        archived = client.get(f"/api/agent/runs/{child.run_id}")
        assert archived.status_code == 200
        assert all(paragraph not in archived.text for paragraph in paragraphs)
    parent = state.repository.get(state.parent.run_id)
    [row] = published_drafts(parent, state.repository.get)
    assert (row["version"], row["publication_status"], row["previous_version"]) == (
        1,
        "draft",
        None,
    )
    assert parent.status != "completed"
    assert (
        not parent.artifacts
        and intermediate_artifacts(parent, state.repository.get) == []
    )
    [event] = [
        event for event in parent.events if event.event_type == "artifact.attached"
    ]
    assert {
        k: event.data[k] for k in ("artifact_id", "child_run_id", "publication_status")
    } == {
        "artifact_id": row["artifact_id"],
        "child_run_id": child.run_id,
        "publication_status": "draft",
    }
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=state.actor.headers) as client:
        response = client.get(row["uri"])
    assert response.status_code == 200, response.text
    assert hashlib.sha256(response.content).hexdigest() == row["metadata"]["sha256"]
    assert [p.text for p in Document(BytesIO(response.content)).paragraphs] == [
        params[DRAFT]["title"],
        *paragraphs,
    ]
    assert (
        state.invoke("retry-agenda", params, *OFFICE_ACTION)["run_id"] == child.run_id
    )
    assert len(state.repository.get(child.run_id).tool_calls) == 1
    assert (
        len(
            [
                e
                for e in state.repository.get(parent.run_id).events
                if e.event_type == "artifact.attached"
            ]
        )
        == 1
    )


def activate_worker(state):
    from app.infrastructure.xiaox.lifecycle import begin_runtime_attempt
    from app.infrastructure.xiaox.queued_runtime import (
        _ClaimedRuntimeRepository,
        bind_worker_feedback_window,
    )

    parent = state.repository.get(state.parent.run_id)
    state.queue.enqueue(parent, requested_by=parent.user_id)
    lease = state.queue.claim("draft-worker", lease_seconds=300, run_id=parent.run_id)
    assert lease and lease.run_id == parent.run_id
    repo = _ClaimedRuntimeRepository(state.repository, lease, lease.lease_owner)

    def start(run, ledger):
        worker_turn = run.metadata["_xiaox_queued_request"]["worker_turn_id"]
        admit_runtime_request(
            run,
            canonical_digest({"turn_id": worker_turn, "owner": run.user_id}),
            "worker",
            worker_turn,
        )
        run.status = "running"
        ledger.update(coordinator_active=True, runtime_status="running")
        begin_runtime_attempt(
            run, ledger, generation=ledger["generation"], host_attempt=1
        )
        bind_worker_feedback_window(repo, ledger, ledger["generation"], 1)

    state.store.record_thread(
        parent.run_id,
        "thread-one",
        generation=parent.metadata["xiaox_runtime"]["generation"],
    )
    state.store.update(parent.run_id, start)
    return repo


@pytest.mark.parametrize("finish", [False, True], ids=["revocation", "final-delivery"])
def test_revision_needs_existing_file_and_original_turn_feedback(
    office, trusted_actor, monkeypatch, tmp_path, finish
):
    from app.application.agent_orchestrator.artifact_files import artifact_path
    from app.db.models.user import Session
    from app.infrastructure.xiaox.binding import XiaoxBindingError
    from app.infrastructure.xiaox.lifecycle import begin_runtime_attempt
    from app.infrastructure.xiaox.queued_runtime import bind_worker_feedback_window

    state = office
    v1 = publish(
        state,
        "initial",
        proposal(["组织者先汇报进度差异，再记录三条可验证的改进措施。"]),
    )
    parent_id = state.parent.run_id
    [first] = published_drafts(state.repository.get(parent_id), state.repository.get)
    previous = {
        "run_id": v1.run_id,
        "artifact_id": first["artifact_id"],
        "sha256": first["metadata"]["sha256"],
    }
    revised = proposal(
        ["各组先用十二分钟讨论上周偏差，然后逐条记录改进期限和负责人。"], previous
    )
    with pytest.raises(XiaoxBindingError, match="修订须引用"):
        state.invoke("before-feedback", revised, *OFFICE_ACTION)
    claimed = activate_worker(state)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=state.actor.headers) as client:

        def feedback(version, turn=state.turn):
            return client.post(
                f"/api/agent/runs/{parent_id}/resume",
                json={
                    "request_id": "review-v1",
                    "message": "请增加各组讨论时间。",
                    "runtime_context": {
                        "queued_feedback_for_turn": turn,
                        "artifact_version": version,
                    },
                },
            )

        assert feedback(previous, "other-turn").status_code == 409
        assert feedback({**previous, "sha256": "0" * 64}).status_code == 409
        received = feedback(previous)
        assert received.status_code == 202, received.text
        assert (
            feedback(previous).json()["feedback_receipt"]
            == received.json()["feedback_receipt"]
        )
        with pytest.raises(XiaoxBindingError, match="已收到补充"):
            state.invoke("premature", revised, *OFFICE_ACTION)
        from tests.fixtures.xiaox_runtime import event

        terminal = event(
            "turn/completed",
            {"turn": {"id": "turn-initial", "status": "completed"}},
            turn_id="turn-initial",
        )
        assert state.store.record_runtime_event(
            parent_id,
            terminal,
            generation=state.store.get(parent_id).metadata["generation"],
            host_attempt=1,
        )

        def next_native_attempt(run, ledger):
            begin_runtime_attempt(
                run, ledger, generation=ledger["generation"], host_attempt=2
            )
            bind_worker_feedback_window(claimed, ledger, ledger["generation"], 2)

        state.store.update(parent_id, next_native_attempt)
        with pytest.raises(XiaoxBindingError, match="已经修改"):
            state.invoke(
                "same-body",
                proposal(
                    ["组织者先汇报进度差异，再记录三条可验证的改进措施。"], previous
                ),
                *OFFICE_ACTION,
            )
        v2 = publish(state, "revised", revised)
        restored = SQLAlchemyAgentRunRepository(
            session_factory=state.actor.factory, auto_create=False
        )
        parent = restored.get(parent_id)
        files = sorted(
            published_drafts(parent, restored.get), key=lambda f: f["version"]
        )
        assert (
            len(files) == 2
            and files[1]["previous_version"] == previous
            and files[1]["version"] == 2
        )
        assert files[0]["name"] == files[1]["name"] == "每周复盘会议议程.docx"
        assert len(v1.tool_calls) == len(v2.tool_calls) == 1
        response = client.get(files[1]["uri"])
        assert response.status_code == 200
        assert (
            Document(BytesIO(response.content)).paragraphs[-1].text
            == revised[DRAFT]["paragraphs"][-1]
        )
        assert (
            hashlib.sha256(response.content).hexdigest()
            == files[1]["metadata"]["sha256"]
            != previous["sha256"]
        )
        if finish:
            from app.domain.shared_services.kitten_ai_document.generate import (
                build_docx_bytes,
            )
            from tests.fixtures.xiaox_goal_review import complete_original_goal
            from tests.fixtures.xiaox_http_runtime import fixture_goal_review

            text = "正式议程：各组先讨论十二分钟，再由记录人确认每项工作的负责人和截止日期。"
            final_doc, _ = build_docx_bytes(
                {"title": "周会正式议程", "sections": [{"paragraphs": [text]}]}
            )
            monkeypatch.setattr(
                "app.application.tools.workflow_tools.adapters.generate_document",
                lambda *args: (final_doc, "正式议程.docx"),
            )
            final_child = state.approve(
                state.invoke(
                    "deliver-final",
                    {"user_request": "交付已修订的会议议程", "output_format": "docx"},
                    *OFFICE_ACTION,
                )
            )
            state.store.receipt_snapshot(parent_id)
            second_terminal = event(
                "turn/completed",
                {"turn": {"id": "turn-two", "status": "completed"}},
                turn_id="turn-two",
            )
            assert state.store.record_runtime_event(
                parent_id,
                second_terminal,
                generation=state.store.get(parent_id).metadata["generation"],
                host_attempt=2,
            )

            def independent_review(prompt):
                report = fixture_goal_review(
                    prompt, kind="write", evidence_ids=[final_child.run_id]
                )
                report["feedback_disposition"] = "none"
                return report

            final = complete_original_goal(
                state, monkeypatch, output=text, reviewer=independent_review
            )
            assert final.parent.status == "completed", final.result.get("goal_coverage")
            assert (
                final.result["business_completed"]
                and final.result["goal_coverage"]["completed"]
            )
            assert (
                final.result["goal_coverage"]["verified"]
                == final.result["goal_coverage"]["required"]
                == 2
            )
            assert (
                len(published_drafts(final.parent, restored.get, source_key=state.key))
                == 2
            )
            assert [
                item["run_id"]
                for item in intermediate_artifacts(final.parent, restored.get)
            ] == [final_child.run_id]
            return
        another_login = trusted_actor(
            user_id=state.actor.user_id,
            tenant_id=state.actor.tenant_id,
            permissions=["tool.generate_office_document.execute"],
        )
        assert (
            client.get(files[1]["uri"], headers=another_login.headers).status_code
            == 403
        )
        other = trusted_actor(tenant_id=state.actor.tenant_id + 1)
        assert client.get(files[1]["uri"], headers=other.headers).status_code in {
            403,
            404,
        }
        with pytest.raises(XiaoxBindingError, match="已有修订"):
            state.invoke("fork", proposal(["其他修订内容。"], previous), *OFFICE_ACTION)
        with monkeypatch.context() as moved:
            moved.setenv("WORKSPACE_ROOT", str(tmp_path / "different-root"))
            assert published_drafts(parent, restored.get) == []
            assert client.get(first["uri"]).status_code == 403
        artifact_path(v1.run_id, first["artifact_id"]).write_bytes(b"changed")
        assert client.get(first["uri"]).status_code in {403, 404}
        assert [f["version"] for f in published_drafts(parent, restored.get)] == [2]
        with state.actor.factory.begin() as db:
            db.delete(db.get(Session, state.actor.session_row_id))
        assert not published_drafts(parent, restored.get)
        assert client.get(files[1]["uri"]).status_code in {401, 403}


def test_original_conversation_projection_and_separate_final_evidence(
    office, monkeypatch
):
    import json

    from app.application.agent_orchestrator.artifact_files import artifact_path
    from app.application.ai_chat.conversation_history import (
        restore_runtime_history_files,
    )
    from app.application.ai_chat.dialogue_memory import conversation_key
    from app.domain.shared_services.kitten_ai_document.generate import build_docx_bytes
    from app.domain.task_lifecycle.agent_runtime_contract import (
        _verified_evidence,
        goal_evidence_snapshot,
    )
    from app.fastapi_routes.domains.agent.route_support import public_run_dict
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    state = office
    initial = proposal(["各组按交付时间线回顾问题并登记负责人。"])
    initial["user_request"] = "synthetic-office-routing-note"
    first = publish(state, "initial", initial)
    root = state.repository.get(state.parent.run_id)
    context = {
        **root.metadata["runtime_context"],
        "mod_id": root.metadata["runtime_context"].get("mod_id", ""),
    }
    target = {
        "run_id": root.run_id,
        "turn_id": state.turn,
        "conversation_id": state.session,
    }

    def history(turn):
        binding = {**target, "turn_id": turn}
        meta = {
            "business_harness": {
                **binding,
                "recall_bound": True,
                "queued_reply": True,
                "conversation_key": conversation_key(context),
            },
            "summary": {**binding, "action": "runtime_reply", "status": "queued"},
            "ui": {"draftArtifacts": [{"uri": "forged"}]},
        }
        page = {
            "messages": [
                {
                    "role": "assistant",
                    "content": "原任务仍在执行",
                    "metadata": json.dumps(meta),
                }
            ]
        }
        restore_runtime_history_files(page, context)
        return json.loads(page["messages"][0]["metadata"])["ui"]

    public = public_run_dict(root, read_run=state.repository.get)
    assert initial[DRAFT]["paragraphs"][0] not in json.dumps(
        public_run_dict(first, read_run=state.repository.get), ensure_ascii=False
    )
    assert initial["user_request"] not in json.dumps(public, ensure_ascii=False)
    [draft] = public["draft_artifacts"]
    assert history(state.turn)["draftArtifacts"] == [draft]
    assert not history("another-turn").get("draftArtifacts")
    assert not history(state.turn).get("outputArtifacts")

    def evidence():
        rows = state.store.receipt_snapshot(root.run_id)
        return _verified_evidence(
            goal_evidence_snapshot(root.metadata["runtime_goal_contract"], rows, "")
        )

    assert evidence() == {}
    final_content, _ = build_docx_bytes(
        {
            "title": "周会正式议程",
            "sections": [
                {"paragraphs": ["会前提交进度，按序核对已指定的改进负责人。"]}
            ],
        }
    )
    monkeypatch.setattr(
        "app.application.tools.workflow_tools.adapters.generate_document",
        lambda *args: (final_content, "正式议程.docx"),
    )
    final_params = {"user_request": "交付正式的周会议程", "output_format": "docx"}
    completed = state.approve(
        state.invoke("ordinary-final", final_params, *OFFICE_ACTION)
    )
    assert set(evidence()) == {completed.run_id}
    assert [
        f["run_id"]
        for f in intermediate_artifacts(
            state.repository.get(root.run_id), state.repository.get
        )
    ] == [completed.run_id]
    newkey = canonical_digest({"turn_id": "new-turn", "owner": root.user_id})

    def advance(run, _):
        admit_runtime_request(run, newkey, "new-brief", "new-turn")
        stage_queued_request(run, newkey, {})
        run.status = "running"

    state.store.update(root.run_id, advance)
    assert (
        published_drafts(state.repository.get(root.run_id), state.repository.get) == []
    )
    assert history(state.turn)["draftArtifacts"] == [draft]
    with pytest.raises(XiaoxBindingError, match="与本轮不同"):
        state.invoke("old-retry", initial, *OFFICE_ACTION)
    artifact_path(first.run_id, draft["artifact_id"]).write_bytes(b"changed")
    assert not history(state.turn).get("draftArtifacts")


def test_draft_honors_the_original_automatic_approval_policy(office):
    state = office
    state.store.update(
        state.parent.run_id,
        lambda run, _: run.metadata["runtime_context"].update(
            chat_approval_mode="auto"
        ),
    )
    receipt = state.invoke(
        "policy", proposal(["讨论每个未交事项的负责人和可交付日期。"]), *OFFICE_ACTION
    )
    child = state.repository.get(receipt["run_id"])
    if receipt.get("pending_approval"):
        assert child.status == "waiting_user" and not published_drafts(
            state.repository.get(state.parent.run_id), state.repository.get
        )
        child = state.approve(receipt)
    else:
        assert receipt.get("verified"), (
            child.status,
            child.error,
            child.steps[0].output,
            receipt,
        )
        assert any(e.event_type == "step.auto_approved" for e in child.events)
    state.store.receipt_snapshot(state.parent.run_id)
    assert [
        f["run_id"]
        for f in published_drafts(
            state.repository.get(state.parent.run_id), state.repository.get
        )
    ] == [child.run_id]


def test_unsettled_model_keeps_verified_draft_without_replay(office, monkeypatch):
    import json

    from app.application.agent_runtime.public_result import public_runtime_result
    from app.application.ai_chat.conversation_history import restore_runtime_history_files
    from app.application.ai_chat.dialogue_memory import conversation_key
    from app.application.ai_chat.queued_chat_delivery import metered_delivery, queued_chat_payload
    from app.domain.task_lifecycle.agent_runtime_results import classify_runtime_result

    child = office.approve(office.invoke("memo", proposal(["仅供测试"]), *OFFICE_ACTION))
    rows = office.store.receipt_snapshot(office.parent.run_id)
    parent = office.repository.get(office.parent.run_id)
    parent.status = "blocked"
    native = parent.metadata["xiaox_runtime"]
    native["model_reconciliation_required"] = True
    result = {"run_id": parent.run_id, "runtime": "xiaox"}
    classify_runtime_result(result, rows, native, "reply", "failed")
    assert result["execution_state"] == "partial" and result["verified_operations"]
    assert result["retryable"] is False and not result["ok"]
    public = public_runtime_result(result)
    for state in ("partial", "unknown"):
        public["execution_state"] = state
        payload = queued_chat_payload(office.repository, parent, public, office.session)
        [file] = payload["data"]["output_artifacts"]
        assert file["run_id"] == child.run_id and file["uri"] in payload["response"]
        assert not payload["requires_reconciliation"] and payload["model_reconciliation_required"]
        assert not payload["success"] and not payload["retryable"]
    assert not metered_delivery(office.repository, parent, public, "other")
    parent.metadata["runtime_requests"][office.key].update(state="returned", result=public)
    monkeypatch.setattr(office.repository, "get", lambda key, get=office.repository.get:
                        parent if key == parent.run_id else get(key))
    context = {"mod_id": "", **parent.metadata["runtime_context"]}
    binding = {"run_id": parent.run_id, "turn_id": office.turn, "conversation_id": office.session}
    meta = {
        "business_harness": dict(**binding, recall_bound=True, queued_reply=True,
                                 conversation_key=conversation_key(context)),
        "summary": dict(**binding, action="runtime_reply", status="unknown"),
    }
    row = {"role": "assistant", "content": "结果待核对", "metadata": json.dumps(meta)}
    restore_runtime_history_files({"messages": [row]}, context)
    assert file["uri"] in row["content"]
    assert json.loads(row["metadata"])["summary"]["status"] == "partial"
    from app.application.task_conversation_store import _refresh_queued_turn

    turn = _refresh_queued_turn(context, {**binding, "status": "partial"}, row)
    assert turn["reply_completed"] and not turn["business_completed"] and file["uri"] in turn["message"]
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=office.actor.headers) as client:
        response = client.get(file["uri"])
        assert response.status_code == 200
        assert hashlib.sha256(response.content).hexdigest() == file["metadata"]["sha256"]
    native["calls"]["unresolved"] = {"state": "unknown"}
    mixed = {}
    classify_runtime_result(mixed, [*rows, {"state": "unknown"}], native, "reply", "failed")
    assert mixed["execution_state"] == "unknown" and not mixed["verified_operations"]
    assert not metered_delivery(office.repository, parent, public, office.key)


def test_failed_native_turn_keeps_previously_published_files(office, monkeypatch):
    from app.domain.shared_services.kitten_ai_document.generate import build_docx_bytes
    from tests.fixtures.xiaox_goal_review import complete_original_goal
    from tests.fixtures.xiaox_http_runtime import fixture_goal_review
    from tests.fixtures.xiaox_runtime import event

    state = office
    publish(state, "initial", proposal(["讨论本周风险；各负责人须列出风险触发条件。"]))
    annex, _ = build_docx_bytes(
        {
            "title": "风险登记表",
            "sections": [{"paragraphs": ["请在会前登记观察到的风险与责任人。"]}],
        }
    )
    monkeypatch.setattr(
        "app.application.tools.workflow_tools.adapters.generate_document",
        lambda *args: (annex, "风险登记表.docx"),
    )
    child = state.approve(
        state.invoke(
            "annex",
            {"user_request": "先交付会议附件", "output_format": "docx"},
            *OFFICE_ACTION,
        )
    )
    state.store.receipt_snapshot(state.parent.run_id)
    monkeypatch.setattr(
        "tests.fixtures.xiaox_runtime.completed",
        lambda text: [
            event("turn/started", {"turn": {"id": "turn-one", "status": "inProgress"}}),
            event("turn/completed", {"turn": {"id": "turn-one", "status": "failed"}}),
        ],
    )
    failed = complete_original_goal(
        state,
        monkeypatch,
        output="",
        reviewer=lambda prompt: fixture_goal_review(
            prompt, kind="write", status="missing", evidence_ids=[]
        ),
    )
    assert failed.parent.status in {"failed", "blocked"} and not failed.result.get(
        "business_completed"
    )
    [draft] = published_drafts(
        failed.parent, state.repository.get, source_key=state.key
    )
    [file] = intermediate_artifacts(failed.parent, state.repository.get)
    assert file["run_id"] == child.run_id
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=state.actor.headers) as client:
        for item in (draft, file):
            response = client.get(item["uri"])
            assert response.status_code == 200
            assert (
                hashlib.sha256(response.content).hexdigest()
                == item["metadata"]["sha256"]
            )
