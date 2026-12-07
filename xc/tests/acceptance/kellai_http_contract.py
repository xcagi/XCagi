"""Explicit two-repository contract test. Set KELLAI_BACKEND and KELLAI_PYTHON to run."""

import hashlib
import hmac
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import pytest

from app.application.tools import kellai
from app.infrastructure import kellai_client
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.kellai_credentials import kellai_keyring as kellai_keyring
from tests.test_services.test_kellai_tools import PARAMS, _observe
from tests.test_services.test_kellai_tools import approved as approved
from tests.test_services.test_kellai_tools import authorized as authorized


@pytest.fixture
def platform():
    class Platform(BaseHTTPRequestHandler):
        def reply(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/oauth/userinfo/":
                self.reply({"data": {"nickname": "Synthetic sender"}})
            elif path == "/api/v1/accounts/7/conversations/28":
                self.reply({"id": 28, "inbox_id": 11, "can_reply": True})
            elif path == "/api/v1/accounts/7/conversations/28/messages":
                self.reply({"payload": [self.server.message, *self.server.replies]})
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path == "/oauth/access_token/":
                grant = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                if grant.get("code") != ["test-grant"]:
                    self.send_error(403)
                    return
                self.reply(
                    {
                        "data": {
                            "open_id": "isolated-sender",
                            "access_token": "isolated-access",
                            "refresh_token": "isolated-refresh",
                            "scope": "im.direct_message",
                        }
                    }
                )
                return
            if urlsplit(self.path).path == "/enterprise/im/message/send/":
                query = parse_qs(urlsplit(self.path).query)
                if query != {"open_id": ["isolated-sender"], "access_token": ["isolated-access"]}:
                    self.send_error(403)
                    return
                self.server.writes.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                self.reply(
                    {"data": {"error_code": 0, "server_msg_id": "simulated-douyin-message-91"}}
                )
                return
            if self.path != "/api/v1/accounts/7/conversations/28/messages":
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.writes.append(body)
            self.server.message = {
                **body,
                "id": 90 + len(self.server.writes),
                "inbox_id": 11,
                "conversation_id": 28,
                "status": "sent",
            }
            self.reply(self.server.message)

    with ThreadingHTTPServer(("127.0.0.1", 0), Platform) as server:
        server.writes = []
        server.replies = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@dataclass
class Gateway:
    webhook_url: str
    webhook_secret: str
    restart: Callable[[], None]


@pytest.fixture
def live_gateway(platform, tmp_path, monkeypatch):
    backend = Path(os.environ["KELLAI_BACKEND"]).resolve(strict=True)
    python = Path(os.environ["KELLAI_PYTHON"]).absolute()
    seed = Path(__file__).resolve().parents[1] / "fixtures" / "kellai_http_server.py"
    ready = tmp_path / "gateway.json"
    provider = f"http://127.0.0.1:{platform.server_port}"
    env = {
        "PATH": os.defpath,
        "HOME": str(tmp_path),
        "PYTHONPATH": str(backend),
        "KELLAI_DATA_DIR": str(tmp_path / "kellai"),
        "KELLAI_CHANNEL_WORKER_ENABLED": "0",
        "KELLAI_DOUYIN_BASE_URL": provider,
        "KELLAI_PUBLIC_BASE_URL": "https://callback.example.test",
        "KELLAI_DOUYIN_SCOPES": "im.direct_message",
        "KELLAI_DOUYIN_STORAGE_KEY": os.urandom(32).hex(),
        "TEST_WEBHOOK_SECRET": os.urandom(32).hex(),
        "TEST_PAIRING_TOKEN": "test-token-" + "x" * 40,
    }
    with ExitStack() as processes:

        def launch(descriptor, *restore):
            proc = processes.enter_context(
                subprocess.Popen(
                    [str(python), str(seed), provider, str(descriptor), *map(str, restore)],
                    env=env,
                    cwd=tmp_path,
                )
            )
            processes.callback(proc.kill)
            deadline = time.monotonic() + 25
            while not descriptor.exists():
                assert proc.poll() is None, "Kellai exited before readiness"
                assert time.monotonic() < deadline, "Kellai start timed out"
                time.sleep(0.05)
            desc = json.loads(descriptor.read_text())
            base_url = f"http://127.0.0.1:{desc['port']}/api/kellai"
            monkeypatch.setattr(
                kellai_client,
                "_BASE",
                f"{base_url}/integrations/xcmax/",
            )
            for key in ("customer_id", "contact_id"):
                monkeypatch.setitem(PARAMS, key, desc[key])
            return proc, f"{base_url}/webhook/chatwoot/{desc['team_id']}"

        proc, webhook_url = launch(ready)

        def restart():
            nonlocal proc
            proc.kill()
            proc.wait(timeout=5)
            proc, gateway.webhook_url = launch(tmp_path / f"after-{proc.pid}.json", ready)

        gateway = Gateway(webhook_url, env["TEST_WEBHOOK_SECRET"], restart)
        yield gateway


def record_delivery_evidence(record, channel, receipt, observations, expected_status, writes):
    # Store only synthetic correlation IDs, receipt status and verifier outcomes.
    # Whole receipts, user content, request headers and credential data stay out.
    send_fields = ("task_id", "approval_id", "request_id", "provider_message_id", "provider_state")
    evidence_fields = ("request_id", "provider_message_id", "provider_source", "delivery_state")
    reads = []
    for report in observations:
        evidence = report["checks"][0]["evidence"]
        reads.append(
            {
                "accepted": report["accepted"],
                "code": report["code"],
                "status": report["status"],
                "observed_at": report["observed_at"],
                "evidence_sha256": report["evidence_sha256"],
                **{key: evidence[key] for key in evidence_fields if key in evidence},
            }
        )
    record(
        f"kellai.{channel}.delivery",
        json.dumps(
            {
                "expected_verification_status": expected_status,
                "send_receipt": {key: receipt[key] for key in send_fields},
                "observations": reads,
                "upstream_writes": len(writes),
            },
            sort_keys=True,
        ),
    )


def test_two_services_confirm_original_delivery_once(
    live_gateway, platform, request, record_testsuite_property
):
    # Seed the approved plan only after the isolated recipient has its real local ID.
    _, run, step, context = request.getfixturevalue("approved")
    result = kellai.execute_kellai("send", dict(PARAMS), context)
    assert result.get("execution_state") == "pending", result
    receipt = result["provider_receipt"]
    assert receipt["provider_state"] == "accepted" and receipt["persisted"] is True
    assert receipt["task_id"] == run.run_id
    assert receipt["approval_id"] == run.metadata["approval_receipt"]["grant_id"]
    assert receipt["request_id"] == platform.message["content_attributes"]["kellai_request_id"]
    pending = _observe(run, step, context, result)
    assert pending["code"] == "result_delivery_confirmation_pending"
    live_gateway.restart()
    assert _observe(run, step, context, result)["code"] == "result_delivery_confirmation_pending"
    platform.message["status"] = "delivered"
    report = _observe(run, step, context, result)
    assert report["accepted"] is True, report
    evidence = report["checks"][0]["evidence"]
    assert evidence["provider_message_id"] == "91" and evidence["provider_source"] == "chatwoot_api"
    platform.message["content"] = "Other original"
    assert _observe(run, step, context, result)["accepted"] is False
    platform.message["content"] = PARAMS["content"]
    platform.message["content_attributes"]["kellai_request_id"] = "other-request"
    assert _observe(run, step, context, result)["accepted"] is False
    assert len(platform.writes) == 1
    record_delivery_evidence(
        record_testsuite_property,
        "chatwoot",
        receipt,
        [pending, report],
        "verified",
        platform.writes,
    )


def test_douyin_official_adapter_waits_for_independent_delivery(
    live_gateway, platform, request, monkeypatch, record_testsuite_property
):
    monkeypatch.setitem(PARAMS, "channel_type", "douyin")
    monkeypatch.setitem(PARAMS, "contact_id", "isolated-recipient")
    _, run, step, context = request.getfixturevalue("approved")
    result = kellai.execute_kellai("send", dict(PARAMS), context)
    assert result.get("execution_state") == "pending", result
    receipt = result["provider_receipt"]
    assert receipt["status"] == receipt["provider_state"] == "accepted"
    assert receipt["provider_message_id"] == "simulated-douyin-message-91"
    assert receipt["task_id"] == run.run_id
    assert receipt["approval_id"] == run.metadata["approval_receipt"]["grant_id"]
    observations = []
    for _ in range(2):
        report = _observe(run, step, context, result)
        observations.append(report)
        assert report["code"] == "result_provider_message_unavailable"
        assert report["accepted"] is False
    assert len(platform.writes) == 1
    assert platform.writes[0]["to_user_id"] == "isolated-recipient"
    assert json.loads(platform.writes[0]["content"]) == {"text": PARAMS["content"]}
    record_delivery_evidence(
        record_testsuite_property, "douyin", receipt, observations, "inconclusive", platform.writes
    )


def stored_chatwoot_send(context, run, step):
    """Dispatch under a frozen contract and persist the untouched sending receipt."""
    from copy import deepcopy

    from app.application.agent_orchestrator.result_verification import (
        bind_execution_receipt,
        freeze_verification_contract,
    )
    from app.application.agent_orchestrator.run_models import ToolCall
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    call = ToolCall(
        tool_id=step.tool_id,
        action=step.action,
        params=deepcopy(step.params),
        step_id=step.step_id,
        node_id=step.node_id,
    )
    freeze_verification_contract(run, step, call, get_tool_action_spec("kellai", "send"), context)
    call.output = kellai.execute_kellai("send", dict(step.params), context)
    assert call.output["execution_state"] == "pending", call.output
    step.output = deepcopy(call.output)
    bind_execution_receipt(call)
    run.tool_calls = [call]
    get_agent_run_repository().save(run)


def test_life_owner_proves_original_reply_sender_and_can_revoke(
    live_gateway, platform, request, trusted_actor, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application import kellai_binding_app_service as binding
    from app.db.models.tenant import Tenant
    from app.fastapi_routes.kellai_binding import router

    actor, run, step, context = request.getfixturevalue("approved")
    other = trusted_actor(tenant_id=actor.tenant_id)
    with actor.factory.begin() as db:
        db.add(Tenant(id=actor.tenant_id, code="owner-test", owner_user_id=actor.user_id))
    stored_chatwoot_send(context, run, step)
    app = FastAPI()
    app.include_router(router)
    headers = {"X-XCMAX-Client-Shell": "enterprise", "X-Kellai-Local-Pairing": "1", **actor.headers}
    base = "/api/kellai/binding/owner-contact"
    with TestClient(app, client=("127.0.0.1", 50000), headers=headers) as client:
        assert client.get(base).status_code == 409
        target = {"run_id": run.run_id, "step_id": step.step_id}
        assert (
            client.post(base + "/challenge", headers=other.headers, json=target).status_code == 403
        )

        def challenge():
            response = client.post(base + "/challenge", json=target)
            assert response.status_code == 200, response.text
            return response.json()["data"]

        def confirm(challenge):
            return client.post(
                base + "/confirm",
                json={"challenge_id": challenge["challenge_id"], "provider_id": 92},
            )

        old = challenge()
        current = challenge()
        reply = {
            "id": 92,
            "inbox_id": 11,
            "conversation_id": 28,
            "private": False,
            "message_type": 0,
            "sender": {"id": 42, "type": "contact"},
            "content_attributes": {"in_reply_to": 91},
            "content": old["reply_text"],
        }
        platform.replies.append(reply)
        assert confirm(old).status_code == 409
        assert confirm(current).status_code == 409
        reply["content"] = current["reply_text"]
        with monkeypatch.context() as clock:
            clock.setattr(
                "app.application.kellai_owner_contact.time", lambda: current["expires_at"] + 1
            )
            assert confirm(current).status_code == 409
        reply["content_attributes"]["in_reply_to"] = 999
        assert confirm(current).status_code == 409
        reply["content_attributes"]["in_reply_to"] = 91
        response = confirm(current)
        assert response.status_code == 200, response.text
        owner = response.json()["data"]
        assert owner["provider_contact_id"] == "42"
        assert owner["user_id"] == str(actor.user_id)
        assert owner["tenant_id"] == str(actor.tenant_id)
        assert owner["contact_id"] == step.params["contact_id"]
        assert owner["life_id"] and owner["owner_binding_id"]
        assert client.get(base).json()["data"] == owner
        assert confirm(current).status_code == 409
        with binding.current_owner_contact(context, owner):
            pass
        assert client.delete(base).status_code == 200
        with pytest.raises(binding.KellaiAuthorizationError):
            with binding.current_owner_contact(context, owner):
                pytest.fail("revoked owner cannot commit")
        current = challenge()
        reply["content"] = current["reply_text"]
        assert confirm(current).status_code == 200
        actor.pair()
        assert client.get(base).status_code == 409
        assert len(platform.writes) == 1


def post_signed_callback(gateway, message):
    url, secret = gateway.webhook_url, gateway.webhook_secret
    payload = {
        **message,
        "event": "message_created",
        "account": {"id": 7},
        "inbox": {"id": 11},
        "conversation": {"id": 28, "inbox_id": 11},
        "message_type": "incoming",
        "created_at": datetime.now(UTC).isoformat(),
    }
    raw = json.dumps(payload).encode()
    timestamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256)
    headers = {
        "Content-Type": "application/json",
        "X-Chatwoot-Signature": "sha256=" + signature.hexdigest(),
        "X-Chatwoot-Timestamp": timestamp,
        "X-Chatwoot-Delivery": f"event-{message['id']}",
    }
    with urlopen(Request(url, data=raw, headers=headers), timeout=10) as response:
        assert response.status == 200


def poll_waiting_owner(factory, monkeypatch):
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
    from app.application.agent_orchestrator.worker_repository import execution_queue_for_runs

    # Each call gets a fresh dispatcher to exercise restart from the original SQL
    # checkpoint. Run its registered owner observer, leaving unrelated workers idle.
    runs = SQLAlchemyAgentRunRepository(session_factory=factory)
    dispatcher = AgentTaskDispatcher(
        run_repository=runs, execution_repository=execution_queue_for_runs(runs)
    )
    start = threading.Thread.start

    def start_owner_only(thread):
        if "-recover-" not in thread.name or thread.name.endswith("-recover-owner_reply"):
            start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", start_owner_only)
        dispatcher._recover_outcomes()
        worker = dispatcher._outcome_workers["owner_reply"]
        worker.thread.join(timeout=10)
        assert worker.outcome == "ok", (worker.outcome, worker.error_type)


@contextmanager
def paired_owner_host(authorized, monkeypatch, tmp_path, platform):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )
    from app.db.models.tenant import Tenant
    from app.fastapi_routes.domains.agent import agent_routes, route_support
    from app.fastapi_routes.kellai_binding import router as binding_router
    from tests.test_services.test_kellai_tools import approved_send

    with authorized.factory.begin() as db:
        db.add(
            Tenant(id=authorized.tenant_id, code="owner-question", owner_user_id=authorized.user_id)
        )
    factory = authorized.factory
    runs = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    for component in [agent_routes, route_support]:
        monkeypatch.setattr(component, "get_agent_run_repository", lambda: runs)
        monkeypatch.setattr(component, "get_task_execution_repository", lambda: queue)
    monkeypatch.setattr(agent_routes, "notify_agent_task_dispatcher", lambda: None)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: runs
    )
    monkeypatch.setattr(
        "app.application.agent_orchestrator.task_execution_repository.get_task_execution_repository",
        lambda: queue,
    )
    headers = {
        "X-XCMAX-Client-Shell": "enterprise",
        "X-Kellai-Local-Pairing": "1",
        **authorized.headers,
    }
    host = FastAPI()
    host.include_router(binding_router)
    host.include_router(agent_routes.router)
    base = "/api/kellai/binding/owner-contact"
    with TestClient(host, client=("127.0.0.1", 50000), headers=headers) as client:
        _, first, first_step, context = approved_send(authorized, monkeypatch, PARAMS, runs)
        stored_chatwoot_send(context, first, first_step)
        platform.message["status"] = "read"
        challenge = client.post(
            base + "/challenge", json={"run_id": first.run_id, "step_id": first_step.step_id}
        )
        assert challenge.status_code == 200, challenge.text
        prompt = challenge.json()["data"]
        reply = {
            "id": 190,
            "inbox_id": 11,
            "conversation_id": 28,
            "message_type": 0,
            "private": False,
            "sender": {"id": 42, "type": "contact"},
            "content_attributes": {"in_reply_to": 91},
            "content": prompt["reply_text"],
        }
        platform.replies.append(reply)
        confirm = client.post(
            base + "/confirm",
            json={"challenge_id": prompt["challenge_id"], "provider_id": 190},
        )
        assert confirm.status_code == 200, confirm.text
        yield client, runs, queue, factory, reply


@pytest.mark.parametrize("automatic", [False, True], ids=["manual", "signed-inbox"])
@pytest.mark.parametrize("authorized", [["customer.edit", "tool.kellai.send"]], indirect=True)
def test_bound_owner_replies_to_second_approved_question_on_original_sql_run(
    live_gateway, platform, authorized, monkeypatch, tmp_path, automatic
):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.workflow.clarification_node import build_clarify_node
    from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
    from tests.test_services.test_kellai_tools import approved_send

    with paired_owner_host(authorized, monkeypatch, tmp_path, platform) as (
        client,
        runs,
        queue,
        factory,
        reply,
    ):
        plan = PlanGraph(
            plan_id="question-fixture",
            intent="create",
            nodes=[
                build_clarify_node(
                    "请输入客户名称",
                    ambient={
                        "target_node_id": "create",
                        "clarification": {
                            "reason": "missing_required",
                            "missing_fields": ["unit_name"],
                        },
                    },
                ),
                WorkflowNode(node_id="create", tool_id="customers", action="create", params={}),
            ],
        )
        work = AgentOrchestrator(repository=runs).start_run_from_plan(
            user_id=str(authorized.user_id),
            message="按名称创建客户",
            plan=plan,
            runtime_context=authorized.context,
        )
        url = f"/api/agent/runs/{work.run_id}/clarification"
        question_id = work.steps[0].step_id
        proposed = client.post(url, json={"step_id": question_id, "prepare_kellai_question": True})
        assert proposed.status_code == 200, proposed.text
        _, sent, step, context = approved_send(
            authorized, monkeypatch, proposed.json()["params"], runs
        )
        stored_chatwoot_send(context, sent, step)
        platform.message["status"] = "read"
        assert platform.message["id"] == 92
        event = {
            "step_id": question_id,
            "kellai_reply": {
                "send_run_id": sent.run_id,
                "send_step_id": step.step_id,
                "provider_message_id": 191,
            },
        }
        incoming = {
            **reply,
            "id": 191,
            "content": "本机测试客户",
            "content_attributes": {"in_reply_to": 91},
        }
        platform.replies.append(incoming)
        if automatic:
            poll_waiting_owner(factory, monkeypatch)
            assert queue.get(work.run_id) is None
            # The first arrival quotes the right question from a different contact.
            wrong = {
                **incoming,
                "id": 192,
                "sender": {"id": 43, "type": "contact"},
                "content_attributes": {"in_reply_to": 92},
            }
            platform.replies.append(wrong)
            post_signed_callback(live_gateway, wrong)
            poll_waiting_owner(factory, monkeypatch)
            checkpoint = runs.get(work.run_id).metadata["kellai_owner_reply_cursor"]
            assert checkpoint["after_id"] > 0 and queue.get(work.run_id) is None
            # A later arrival has an older provider number. The signed notification
            # alone cannot resume work while the independent original disagrees.
            signed = {**incoming, "content_attributes": {"in_reply_to": 92}}
            post_signed_callback(live_gateway, signed)
            poll_waiting_owner(factory, monkeypatch)
            assert queue.get(work.run_id) is None
            incoming["content_attributes"]["in_reply_to"] = 92
            post_signed_callback(live_gateway, signed)
            poll_waiting_owner(factory, monkeypatch)
        else:
            wrong_question = client.post(url, json=event)
            assert wrong_question.status_code == 409, wrong_question.text
            assert queue.get(work.run_id) is None
            incoming["content_attributes"]["in_reply_to"] = 92
            incoming["sender"] = {"id": 43, "type": "contact"}
            assert client.post(url, json=event).status_code == 400
            incoming["sender"] = reply["sender"]
            accepted = client.post(url, json=event)
            assert accepted.status_code == 202, accepted.text
        result = runs.get(work.run_id)
        assert result.steps[1].params == {"unit_name": "本机测试客户"}
        assert not result.tool_calls and result.metadata["dispatch"]["approved_step_id"] == ""
        assert any(e.event_type == "step.owner_reply_verified" for e in result.events)
        assert (
            "kellai_owner_question" not in result.metadata
            and queue.get(work.run_id).state == "queued"
        )
        if automatic:
            poll_waiting_owner(factory, monkeypatch)
        else:
            assert client.post(url, json=event).status_code == 400
        assert len(platform.writes) == 2 and runs.get(work.run_id).to_dict() == result.to_dict()


def execute_notice_claim(runs, queue, run_id, monkeypatch, tmp_path):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
    from tests.fixtures.kellai_notification_worker import LoopbackKellaiExecutor

    worker_id = "fixture-dispatcher"
    claim = queue.claim(worker_id, lease_seconds=180)
    assert claim.run_id == run_id
    monkeypatch.setenv("XCAGI_KELLAI_TEST_DIRECTORY", str(tmp_path))
    dispatcher = AgentTaskDispatcher(
        run_repository=runs,
        execution_repository=queue,
        orchestrator_factory=lambda repository: AgentOrchestrator(
            repository=repository, tool_executor=LoopbackKellaiExecutor()
        ),
    )
    dispatcher._execute_claim(claim, worker_id)
    return runs.get(run_id)


@pytest.mark.parametrize("authorized", [["customer.edit", "tool.kellai.send"]], indirect=True)
def test_notice_of_original_event_uses_one_approved_dispatch_and_independent_readback(
    live_gateway, platform, authorized, monkeypatch, tmp_path
):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.workflow.workflow_types import PlanGraph, WorkflowNode

    with paired_owner_host(authorized, monkeypatch, tmp_path, platform) as (
        client,
        runs,
        queue,
        _,
        _,
    ):
        orchestrator = AgentOrchestrator(repository=runs)
        source = orchestrator.start_task_from_plan(
            user_id=str(authorized.user_id),
            message="等待原步骤审批",
            runtime_context=authorized.context,
            plan=PlanGraph(
                plan_id="owner-notification-proof",
                intent="create",
                nodes=[
                    WorkflowNode(
                        node_id="create",
                        tool_id="customers",
                        action="create",
                        params={"unit_name": "隔离测试"},
                    )
                ],
            ),
        )
        event = next(e for e in source.events if e.event_type == "task.approval_required")
        url = f"/api/agent/runs/{source.run_id}/events/{event.event_id}/notify-owner"
        assert client.post(url, json={"content": "任务已完成"}).status_code == 400
        assert (
            client.post(url.replace(event.event_id, source.events[0].event_id)).status_code == 409
        )
        # Simulate a process stopping after the origin records the notification and
        # before the approval run is created; retry using a fresh original snapshot.
        from app.application.agent_orchestrator.kellai_owner_notification import (
            prepare_owner_notification,
        )

        def stop_publication(*args, **kwargs):
            raise RuntimeError("test interruption after source CAS")

        with monkeypatch.context() as stopped:
            stopped.setattr(runs, "create_task_run", stop_publication)
            with pytest.raises(RuntimeError, match="test interruption"):
                prepare_owner_notification(
                    runs.get(source.run_id),
                    event.event_id,
                    context=authorized.context,
                    repository=runs,
                    orchestrator=orchestrator,
                )
        original_notice = runs.get(source.run_id).metadata["kellai_owner_notifications"][
            event.event_id
        ]
        assert runs.get(original_notice["send_run_id"]) is None and len(platform.writes) == 1
        proposed_by_agent = kellai.execute_kellai(
            "prepare_owner_notification",
            {"run_id": source.run_id, "event_id": event.event_id},
            authorized.context,
        )
        assert proposed_by_agent.get("success") is True, proposed_by_agent
        assert "approval" not in proposed_by_agent["data"]
        prepared = client.post(url)
        assert prepared.status_code == 200, prepared.text
        offer = prepared.json()
        notice_id = offer["data"]["run_id"]
        assert (
            notice_id
            == original_notice["send_run_id"]
            == proposed_by_agent["data"]["notification_run_id"]
        )
        assert offer["data"]["status"] == "waiting_user"
        assert client.post(url).json()["data"]["run_id"] == notice_id
        assert len(platform.writes) == 1 and queue.get(notice_id) is None
        approve = client.post(
            f"/api/agent/runs/{notice_id}/continue",
            json={"approval_grant": offer["approval"]["grant"]},
        )
        assert approve.status_code == 202, approve.text
        assert queue.get(notice_id).state == "queued" and len(platform.writes) == 1
        notice = execute_notice_claim(runs, queue, notice_id, monkeypatch, tmp_path)
        assert len(platform.writes) == 2, (
            notice.status,
            notice.error,
            notice.steps[0].output,
            notice.tool_calls,
        )
        assert "等待审批" in platform.message["content"]
        assert "owner_notification" not in platform.writes[-1]
        assert client.post(url).json()["data"]["run_id"] == notice_id
        assert queue.claim("fixture-dispatcher", lease_seconds=180) is None
        assert len(platform.writes) == 2
        platform.message["status"] = "read"
        checked = client.post(f"/api/agent/runs/{notice_id}/verify")
        assert checked.status_code == 200, checked.text
        verified = runs.get(notice_id)
        assert any(
            (call.metadata.get("verification") or {}).get("status") == "verified"
            for call in verified.tool_calls
        ), checked.text
        if verified.status == "queued":
            verified = execute_notice_claim(runs, queue, notice_id, monkeypatch, tmp_path)
        assert verified.status == "completed" and len(platform.writes) == 2
        recursive = next(
            (e for e in verified.events if e.event_type == "run.completed"), verified.events[-1]
        )
        assert (
            client.post(
                f"/api/agent/runs/{notice_id}/events/{recursive.event_id}/notify-owner"
            ).status_code
            == 403
        )
        cmd = runs.request_task_control(source.run_id, "cancel", requested_by=source.user_id)
        assert client.post(url).status_code == 409
        assert len(platform.writes) == 2
        runs.mark_task_control(cmd.command_id, "superseded")
        # A binding replacement between the worker check and the native credential
        # fence cannot use the previous owner's ticket to contact the provider.
        from app.application import kellai_binding_app_service as binding
        from app.domain.shared_services import kellai_binding_store, kellai_credentials

        ticket = binding.scoped_connection(context=authorized.context, scope="messages.send")
        ticket["expected_owner_binding_id"] = "superseded-synthetic-owner"
        with pytest.raises(kellai_credentials.KellaiCredentialError):
            with kellai_binding_store.outbound_grant(ticket, "messages.send"):
                pytest.fail("stale owner cannot acquire the provider credential")
        for control in ("cancel", "revoke"):
            another = orchestrator.start_task_from_plan(
                user_id=source.user_id,
                message="隔离测试原任务",
                runtime_context=authorized.context,
                plan=PlanGraph(
                    plan_id="stopped-notice-" + control,
                    intent="待测试步骤",
                    nodes=[
                        WorkflowNode(
                            node_id="create",
                            tool_id="customers",
                            action="create",
                            params={"unit_name": "隔离测试客户"},
                        )
                    ],
                ),
            )
            waiting = next(e for e in another.events if e.event_type == "task.approval_required")
            other_url = f"/api/agent/runs/{another.run_id}/events/{waiting.event_id}/notify-owner"
            prepared = client.post(other_url).json()
            send_id = prepared["data"]["run_id"]
            approve = client.post(
                f"/api/agent/runs/{send_id}/continue",
                json={"approval_grant": prepared["approval"]["grant"]},
            )
            assert approve.status_code == 202, approve.text
            if control == "cancel":
                runs.request_task_control(another.run_id, "cancel", requested_by=source.user_id)
            else:
                assert client.delete("/api/kellai/binding/owner-contact").status_code == 200
            rejected = execute_notice_claim(runs, queue, send_id, monkeypatch, tmp_path)
            assert rejected.status in {"blocked", "failed"}, rejected.status
            assert len(platform.writes) == 2
        assert client.post(url).status_code in {403, 409}


@pytest.mark.parametrize("authorized", [["customer.edit", "tool.kellai.send"]], indirect=True)
def test_completion_notice_requires_verified_original_and_has_its_own_receipt(
    live_gateway, platform, authorized, monkeypatch, tmp_path
):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.run_models import AgentRun
    from app.application.workflow.workflow_types import PlanGraph, WorkflowNode

    with paired_owner_host(authorized, monkeypatch, tmp_path, platform) as (
        client,
        runs,
        queue,
        _,
        _,
    ):
        unproved = AgentRun(
            user_id=str(authorized.user_id),
            status="completed",
            message="已完成",
            metadata={"runtime_context": authorized.context},
        )
        unproved.add_event("run.completed", "已验收完成", {"accepted": True})
        runs.save(unproved)
        assert (
            client.post(
                f"/api/agent/runs/{unproved.run_id}/events/{unproved.events[0].event_id}/notify-owner"
            ).status_code
            == 409
        )
        plan = PlanGraph(
            plan_id="original-business-delivery",
            intent="发送原业务消息",
            nodes=[
                WorkflowNode(
                    node_id="business",
                    tool_id="kellai",
                    action="send",
                    params={**PARAMS, "content": "隔离环境的原始业务消息"},
                    risk="high",
                    idempotent=False,
                )
            ],
        )
        source = AgentOrchestrator(repository=runs).start_task_from_plan(
            user_id=str(authorized.user_id),
            message=plan.intent,
            plan=plan,
            runtime_context=authorized.context,
        )
        original_path = f"/api/agent/runs/{source.run_id}"
        grant = client.get(original_path).json()["approval"]["grant"]
        accepted = client.post(original_path + "/continue", json={"approval_grant": grant})
        assert accepted.status_code == 202, accepted.text
        source = execute_notice_claim(runs, queue, source.run_id, monkeypatch, tmp_path)
        assert len(platform.writes) == 2, (source.status, source.error, source.steps[0].output)
        platform.message["status"] = "read"
        report = client.post(original_path + "/verify")
        assert report.status_code == 200, report.text
        source = runs.get(source.run_id)
        if source.status == "queued":
            source = execute_notice_claim(runs, queue, source.run_id, monkeypatch, tmp_path)
        assert source.status == "completed", source.error
        assert len(platform.writes) == 2
        event = next(e for e in source.events if e.event_type == "run.completed")
        url = f"{original_path}/events/{event.event_id}/notify-owner"
        offer = client.post(url)
        assert offer.status_code == 200, offer.text
        proposed = offer.json()
        notice_id = proposed["data"]["run_id"]
        approved = client.post(
            f"/api/agent/runs/{notice_id}/continue",
            json={"approval_grant": proposed["approval"]["grant"]},
        )
        assert approved.status_code == 202, approved.text
        notice = execute_notice_claim(runs, queue, notice_id, monkeypatch, tmp_path)
        assert len(platform.writes) == 3, (notice.status, notice.error, notice.steps[0].output)
        assert "独立核实" in platform.message["content"]
        platform.message["status"] = "read"
        readback = client.post(f"/api/agent/runs/{notice_id}/verify")
        assert readback.status_code == 200, readback.text
        assert runs.get(notice_id).tool_calls[0].metadata["verification"]["status"] == "verified"
        assert client.post(url).json()["data"]["run_id"] == notice_id
        # /verify enqueues retirement of the already verified effects on the same worker.
        if runs.get(notice_id).status == "queued":
            settled = execute_notice_claim(runs, queue, notice_id, monkeypatch, tmp_path)
            assert settled.status == "completed", settled.error
        assert queue.claim("fixture-dispatcher", lease_seconds=120) is None
        assert len(platform.writes) == 3
