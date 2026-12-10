from __future__ import annotations

import json
import stat
import time
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_super_employee_canonical import approve
from tests.test_application.test_super_employee_canonical import core as core
from tests.test_application.test_super_employee_worktree_exit import git
from tests.test_application.test_super_employee_worktree_exit import repository as repository
from tests.test_services.test_mobile_relay_e2ee_enforcement import _paired_with_public_key
from tests.test_services.test_mobile_relay_e2ee_enforcement import relay_e2ee as relay_e2ee


@pytest.fixture
def published_codex_task(core, repository, monkeypatch):
    """Produce a receipt through real approval, verification, Git publication and readback."""
    service, writes = core.service, []
    monkeypatch.setattr(service, "_cli_path", lambda: "fixture-cli")
    monkeypatch.setattr(service, "_cli_workspace", lambda context: str(repository))
    monkeypatch.setattr(service._git_mgr, "relay_persistent_worktree_path", lambda: "")
    monkeypatch.delenv("XCMAX_CLAUDE_VERIFY_CMD", raising=False)

    def publish(message, body):
        def write_source(cmd, cwd, *timeouts):
            writes.append(Path(cwd))
            (writes[-1] / "feature.py").write_text("answer = 42\n", encoding="utf-8")
            return 0, body, "", ""

        monkeypatch.setattr(service, "_run_cli_idle", write_source)
        options = {**core.context, "device_scope": "local_device", "mode": "code"}
        first = service.invoke(user_id=core.actor.user_id, message=message, context=options)
        assert first["execution_state"] == "waiting_approval" and not writes
        approve(core, first)
        result = service.invoke(user_id=core.actor.user_id, message=message, context=options)
        assert result["execution_state"] == "completed" and len(writes) == 1
        run = core.repo.get(first["run_id"])
        assert len(run.tool_calls) == 1 and run.steps[0].attempt_count == 1
        receipt = result["assistant_message"]["development_receipt"]
        assert receipt["request_id"] == options["request_id"]
        assert receipt["verified"] is True and receipt["published"] is True
        assert (
            git(
                "--git-dir",
                repository.parent / "origin.git",
                "show",
                f"{receipt['branch']}:feature.py",
            )
            == "answer = 42"
        )
        assert not writes[0].exists()
        return SimpleNamespace(user_id=core.actor.user_id, service=service, result=result)

    return publish


def test_relay_poll_backoff_is_bounded_and_resets():
    from app.services import mobile_relay_desktop_client as relay

    assert (
        relay._relay_poll_backoff_seconds(
            0,
            base_interval=4,
            max_interval=300,
        )
        == 4
    )
    assert (
        relay._relay_poll_backoff_seconds(
            1,
            base_interval=4,
            max_interval=300,
        )
        == 4
    )
    assert (
        relay._relay_poll_backoff_seconds(
            4,
            base_interval=4,
            max_interval=300,
        )
        == 32
    )
    assert (
        relay._relay_poll_backoff_seconds(
            99,
            base_interval=4,
            max_interval=300,
        )
        == 300
    )


def test_register_desktop_relay_uses_stable_device_id(monkeypatch, tmp_path):
    from app.services import mobile_relay_desktop_client as relay
    from app.utils.device_system import device_identity

    posted: list[dict] = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": {
                    "relay_id": "relay-1",
                    "desktop_token": "secret",
                    "pairing_code": "123456",
                    "relay_base_url": "https://xiu-ci.com/fhd-api/",
                }
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            posted.append(kwargs["json"])
            return FakeResponse()

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("XCAGI_DEVICE_ID", raising=False)
    config_file = tmp_path / "mobile_relay_desktop.json"
    monkeypatch.setattr(relay, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(relay, "_LEGACY_CONFIG_FILE", tmp_path / "legacy_mobile_relay_desktop.json")
    monkeypatch.setattr(relay, "_LEGACY_MIGRATION_DONE", False)
    monkeypatch.setattr(relay.httpx, "Client", FakeClient)
    monkeypatch.setattr(relay, "start_desktop_relay_poller", lambda: True)
    device_identity._cached = None

    relay.register_desktop_relay(host="192.168.0.38", port=17500)
    config_file.unlink()
    device_identity._cached = None
    relay.register_desktop_relay(host="192.168.0.38", port=17501, force_new=True)

    assert len(posted) == 2
    assert posted[0]["device_id"] == posted[1]["device_id"]
    assert posted[0]["device_id"] != "192.168.0.38:17500"
    assert posted[0]["capabilities"]["port"] == 17500
    assert posted[1]["capabilities"]["port"] == 17501


def test_register_desktop_relay_hides_cached_pairing_on_timeout(monkeypatch, tmp_path):
    from app.services import mobile_relay_desktop_client as relay

    config_file = tmp_path / "mobile_relay_desktop.json"
    config_file.write_text(
        json.dumps(
            {
                "relay_id": "relay-cached",
                "desktop_token": "desktop-secret",
                "pairing_code": "123456",
                "relay_base_url": "https://xiu-ci.com/fhd-api/",
                "registered_at": int(time.time()),
            }
        ),
        encoding="utf-8",
    )

    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            raise relay.httpx.ConnectTimeout("handshake timeout")

    monkeypatch.setattr(relay, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(relay.httpx, "Client", FailingClient)
    monkeypatch.setattr(relay, "start_desktop_relay_poller", lambda: True)

    payload = relay.register_desktop_relay(host="192.168.0.38", port=17500)

    assert payload is None


def test_register_desktop_relay_invalid_base_url_returns_none(monkeypatch, tmp_path):
    from app.services import mobile_relay_desktop_client as relay

    config_file = tmp_path / "mobile_relay_desktop.json"
    config_file.write_text(
        json.dumps(
            {
                "relay_id": "relay-from-another-base",
                "desktop_token": "desktop-secret",
                "pairing_code": "736559",
                "relay_base_url": "https://xiu-ci.com/fhd-api/",
                "registered_at": int(time.time()),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("XCAGI_RELAY_BASE_URL", "http://:")
    monkeypatch.setattr(relay, "_CONFIG_FILE", config_file)

    payload = relay.register_desktop_relay(host="192.168.0.38", port=17500, force_new=True)

    assert payload is None


def test_pending_relay_identity_available_after_lan_pairing(monkeypatch):
    from app.fastapi_routes import mobile_api_extensions as ext

    monkeypatch.setattr(
        "app.application.facades.mobile_relay_facade.cached_desktop_relay_payload",
        lambda: {
            "relay_id": "pending-relay-1",
            "pairing_code": "123456",
            "relay_base_url": "https://xiu-ci.com/fhd-api/",
            "paired": False,
        },
    )
    result = ext._cached_desktop_relay_for_account_binding()
    assert result is not None
    assert result["relay_id"] == "pending-relay-1"


def test_execute_task_waits_for_real_codex_result(monkeypatch, published_codex_task):
    from app.services import mobile_relay_desktop_client as relay

    original = published_codex_task("修复并测试", "改动文件：feature.py。")
    row = original.result["assistant_message"]
    delivered, reads = deepcopy(row), []

    class FakeCodexService:
        def invoke(self, **kwargs):
            assert kwargs["user_id"] == original.user_id
            return {
                "dispatch": {**original.result["dispatch"], "status": "accepted"},
                "assistant_message": {"role": "system", "body": "已派发"},
            }

        def list_messages(self, **kwargs):
            assert kwargs["user_id"] == original.user_id
            reads.append(kwargs)
            return [] if len(reads) == 1 else [delivered]

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", FakeCodexService)
    monkeypatch.setenv("XCAGI_RELAY_CODEX_WAIT_INTERVAL_SEC", "0.05")
    task = {
        "task_id": "relay-task-1",
        "kind": "codex.invoke",
        "created_by_user_id": original.user_id,
        "payload": {"message": "修复并测试"},
    }
    result = relay._execute_task(task)

    assert result["_relay_status"] == "completed"
    assert "改动文件" in result["codex"]["assistant_message"]["body"]
    assert result["codex"]["assistant_message"] == row and len(reads) == 2
    assert row in original.service.list_messages(user_id=original.user_id)
    for invalid in (None, {"request_id": "other"}, {"verified": False}, {"published": False}):
        delivered = deepcopy(row)
        if invalid is None:
            delivered.pop("development_receipt")
        else:
            delivered["development_receipt"].update(invalid)
        rejected = relay._execute_task(task)
        assert rejected["_relay_status"] == "blocked" and rejected["ok"] is False
        assert rejected["reconciliation_required"] and rejected["retryable"] is False


def test_execute_task_marks_blocked_terminal_result_as_blocked(monkeypatch):
    from app.services import mobile_relay_desktop_client as relay

    class FakeCodexService:
        def invoke(self, **kwargs):
            return {
                "dispatch": {
                    "request_id": "req-blocked",
                    "task_id": "para-blocked",
                    "status": "accepted",
                    "accepted": True,
                },
                "assistant_message": {"role": "system", "body": "已派发"},
            }

        def list_messages(self, **kwargs):
            return [
                {
                    "role": "assistant",
                    "kind": "codex_result",
                    "dispatch_request_id": "req-blocked",
                    "task_id": "para-blocked",
                    "body": "BLOCKED: 未完成；当前没有执行权限，未修改文件。",
                }
            ]

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", FakeCodexService)
    result = relay._execute_task(
        {
            "task_id": "relay-task-blocked",
            "kind": "codex.invoke",
            "created_by_user_id": 7,
            "payload": {"message": "修复并测试移动端派工闭环"},
        }
    )

    assert result["_relay_status"] == "blocked"
    assert result["ok"] is False
    assert "BLOCKED" in result["error"]


def test_execute_task_requires_typed_merge_request_and_sealed_branch(
    monkeypatch, repository, relay_e2ee
):
    from app.application import relay_workspace
    from app.application.desktop_relay import e2ee
    from app.services import mobile_relay_desktop_client as relay

    branch, target = "mobile-group/task-123", "feat/quality-to-9"
    origin = repository.parent / "origin.git"
    git("-C", repository, "branch", "-M", target)
    git("-C", repository, "push", "origin", target)
    git("-C", repository, "switch", "-c", branch)
    (repository / "feature.py").write_text("answer = 42\n", encoding="utf-8")
    git("-C", repository, "add", "feature.py")
    git("-C", repository, "commit", "-m", "feature")
    git("-C", repository, "push", "origin", branch)
    git("-C", repository, "switch", target)
    monkeypatch.setattr(relay_workspace, "_inferred_xcmax_repo_root", lambda: str(repository))
    monkeypatch.setenv("XCMAX_GIT_MERGE_BASE", target)
    monkeypatch.delenv("XCMAX_CLAUDE_VERIFY_CMD", raising=False)
    desktop = _paired_with_public_key(relay_e2ee, user_id=7, presence_scope="admin:test")
    worker = {"relay_id": desktop["relay_id"], "desktop_token": desktop["desktop_token"]}
    dispatch = Mock(wraps=relay.handle_git_op)

    class ShouldNotRunCodex:
        def __init__(self):
            raise AssertionError("Git intent must not start a coding task")

    monkeypatch.setattr(relay, "handle_git_op", dispatch)
    monkeypatch.setattr(relay, "CodexSuperEmployeeService", ShouldNotRunCodex)

    def execute(kind, payload, key):
        envelope, phone_key, _ = e2ee.seal_payload(payload, desktop["public_key"])
        request = {
            "relay_id": desktop["relay_id"],
            "kind": kind,
            "payload": envelope,
            "client_request_id": key,
            "presence_scope": "admin:test",
        }
        assert relay_e2ee.service.create_task(user_id=8, **request) is None
        queued = relay_e2ee.service.create_task(user_id=7, **request)
        [claim] = relay_e2ee.service.poll_desktop(**worker)["tasks"]
        assert claim["task_id"] == queued["task_id"] and claim["created_by_user_id"] == 7
        fields, shared = e2ee.open_envelope(claim["payload"], desktop["private_key"])
        assert fields == payload
        result = relay._execute_task({**claim, "payload": fields})
        status = result.get("_relay_status", "completed" if result.get("ok") else "failed")
        sealed = e2ee.seal_result(result, shared, ref=envelope["ref"])
        assert (
            relay_e2ee.service.complete_desktop_task(
                **worker, task_id=claim["task_id"], status=status, result=sealed
            )
            is not None
        )
        stored = relay_e2ee.service.get_task(
            user_id=7, task_id=claim["task_id"], presence_scope="admin:test"
        )
        assert stored["status"] == status
        assert e2ee.open_result(stored["result"], phone_key, desktop["public_key"]) == result
        return status, result

    before = git("--git-dir", origin, "rev-parse", target)
    status, rejected = execute(
        "codex.invoke",
        {
            "message": "MERGE_BRANCH_TASK_SOURCE_mobile-group/task-123"
            "_TARGET_CURRENT_feat/quality-to-9_CHECK_GIT_STATUS_FIRST"
        },
        "chat-is-not-approval",
    )
    assert status == "blocked" and rejected["ok"] is False
    dispatch.assert_not_called()
    assert git("--git-dir", origin, "rev-parse", target) == before
    status, result = execute(
        "git.merge", {"branch": branch, "target_branch": target}, "confirmed-merge"
    )
    assert status == "completed" and result["ok"] is True
    dispatch.assert_called_once_with("git.merge", {"branch": branch, "target_branch": target})
    assert git("--git-dir", origin, "show", f"{target}:feature.py") == "answer = 42"
    assert git("--git-dir", origin, "rev-parse", target) != before


def test_execute_task_does_not_treat_generic_merge_word_as_git_op(
    monkeypatch, published_codex_task
):
    from app.services import mobile_relay_desktop_client as relay

    message = "合并首页和个人资料页的交互逻辑，修复测试"
    original = published_codex_task(
        message, "已合并首页和个人资料页的交互逻辑。改动文件：feature.py。"
    )
    calls = []

    class FakeCodexService:
        def invoke(self, **kwargs):
            assert kwargs["user_id"] == original.user_id and kwargs["message"] == message
            calls.append(kwargs)
            return deepcopy(original.result)

    def fail_git_op(kind, payload):
        raise AssertionError("generic development wording should not call git op")

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", FakeCodexService)
    monkeypatch.setattr(relay, "handle_git_op", fail_git_op)

    task = {
        "task_id": "relay-task-generic-merge",
        "kind": "codex.invoke",
        "created_by_user_id": original.user_id,
        "payload": {"message": message},
    }
    # A selected Git branch makes merge wording ambiguous and still needs the typed action.
    ambiguous = relay._execute_task(
        {**task, "payload": {**task["payload"], "context": {"branch": "mobile-group/task-123"}}}
    )
    assert ambiguous["_relay_status"] == "blocked" and not calls
    result = relay._execute_task(task)

    assert result["_relay_status"] == "completed"
    assert "已合并首页" in result["codex"]["assistant_message"]["body"]
    assert len(calls) == 1
    assert result["codex"]["assistant_message"] == original.result["assistant_message"]


def test_execute_task_blocks_progress_body_without_evidence(monkeypatch):
    from app.services import mobile_relay_desktop_client as relay

    class FakeCodexService:
        def invoke(self, **kwargs):
            return {
                "dispatch": {
                    "request_id": "req-progress",
                    "task_id": "para-progress",
                    "status": "accepted",
                    "accepted": True,
                },
                "assistant_message": {"role": "system", "body": "已派发"},
            }

        def list_messages(self, **kwargs):
            return [
                {
                    "role": "assistant",
                    "kind": "codex_result",
                    "dispatch_request_id": "req-progress",
                    "task_id": "para-progress",
                    "body": "正在搜索代码库中与群组任务讨论相关的实现；正在实现移动端展示。",
                }
            ]

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", FakeCodexService)
    result = relay._execute_task(
        {
            "task_id": "relay-task-progress",
            "kind": "codex.invoke",
            "created_by_user_id": 7,
            "payload": {"message": "修复超级开发部任务讨论和验收假阳性"},
        }
    )

    assert result["_relay_status"] == "blocked"
    assert result["ok"] is False
    assert "正在搜索" in result["error"]


def test_execute_task_marks_dispatch_unavailable_as_blocked(monkeypatch):
    from app.services import mobile_relay_desktop_client as relay

    class FakeCodexService:
        def invoke(self, **kwargs):
            return {
                "dispatch": {
                    "request_id": "req-2",
                    "status": "queued",
                    "accepted": False,
                    "reason": "para_no_online_codex_device",
                }
            }

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", FakeCodexService)
    result = relay._execute_task(
        {
            "task_id": "relay-task-2",
            "kind": "codex.invoke",
            "created_by_user_id": 7,
            "payload": {"message": "打包 APK"},
        }
    )

    assert result["_relay_status"] == "blocked"
    assert result["error"] == "para_no_online_codex_device"


def _seed_config(path, relay_id: str) -> None:
    path.write_text(
        json.dumps(
            {
                "relay_id": relay_id,
                "desktop_token": "tok-" + relay_id,
                "pairing_code": "654321",
                "relay_base_url": "https://xiu-ci.com/fhd-api/",
                "exp": int(time.time()) + 86400,
            }
        ),
        encoding="utf-8",
    )


def test_read_config_migrates_legacy_when_stable_missing(monkeypatch, tmp_path):
    """源码升级后：稳定路径没配置而旧路径(仓库根回落)有 → 一次性迁移，保住既有配对。"""
    from app.services import mobile_relay_desktop_client as relay

    stable = tmp_path / "stable" / "mobile_relay_desktop.json"
    legacy = tmp_path / "legacy" / "mobile_relay_desktop.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    _seed_config(legacy, "paired-877")

    monkeypatch.setattr(relay, "_CONFIG_FILE", stable)
    monkeypatch.setattr(relay, "_LEGACY_CONFIG_FILE", legacy)
    monkeypatch.setattr(relay, "_LEGACY_MIGRATION_DONE", False)

    relay._migrate_legacy_config_once()
    cfg = relay._read_config()
    assert cfg.get("relay_id") == "paired-877"
    assert stable.is_file()  # 已迁移落盘
    assert stat.S_IMODE(stable.stat().st_mode) == 0o600
    assert stat.S_IMODE(legacy.stat().st_mode) == 0o600


def test_read_config_never_overwrites_existing_stable_config(monkeypatch, tmp_path):
    """稳定路径已有权威绑定时，绝不能被旧路径(可能是 pending 的污染身份)覆盖。"""
    from app.services import mobile_relay_desktop_client as relay

    stable = tmp_path / "stable" / "mobile_relay_desktop.json"
    legacy = tmp_path / "legacy" / "mobile_relay_desktop.json"
    stable.parent.mkdir(parents=True, exist_ok=True)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    _seed_config(stable, "paired-877")
    _seed_config(legacy, "pending-29e")

    monkeypatch.setattr(relay, "_CONFIG_FILE", stable)
    monkeypatch.setattr(relay, "_LEGACY_CONFIG_FILE", legacy)
    monkeypatch.setattr(relay, "_LEGACY_MIGRATION_DONE", False)

    relay._migrate_legacy_config_once()
    cfg = relay._read_config()
    assert cfg.get("relay_id") == "paired-877"
    assert stat.S_IMODE(stable.stat().st_mode) == 0o600


def test_unlink_after_migration_does_not_restore_legacy_on_restart(monkeypatch, tmp_path):
    from app.services import mobile_relay_desktop_client as relay

    stable = tmp_path / "stable" / "mobile_relay_desktop.json"
    legacy = tmp_path / "legacy" / "mobile_relay_desktop.json"
    legacy.parent.mkdir(parents=True)
    _seed_config(legacy, "paired-877")
    monkeypatch.setattr(relay, "_CONFIG_FILE", stable)
    monkeypatch.setattr(relay, "_LEGACY_CONFIG_FILE", legacy)
    monkeypatch.setattr(relay, "_LEGACY_MIGRATION_DONE", False)

    relay._migrate_legacy_config_once()
    assert relay._read_config()["relay_id"] == "paired-877"
    stable.unlink()
    monkeypatch.setattr(relay, "_LEGACY_MIGRATION_DONE", False)
    relay._migrate_legacy_config_once()

    assert relay._read_config() == {}
    assert not stable.exists()


class _CaptureCodexService:
    """记录 invoke 收到的 context，用于断言中继的路由意图。"""

    captured: dict = {}

    def invoke(self, **kwargs):
        type(self).captured = dict(kwargs.get("context") or {})
        return {
            "dispatch": {"request_id": "r", "status": "completed", "accepted": True},
            "assistant_message": {
                "role": "assistant",
                "body": "已新增 RELAY_OK.md。改动文件：RELAY_OK.md",
            },
        }

    def list_messages(self, **kwargs):
        return []


def test_execute_task_workorder_forces_local_cli_and_keeps_code_mode(monkeypatch):
    """群工单：必须本地 CLI 真执行(force_cli_direct)且保持 mode=code(判为开发任务)，不再被当聊天回避执行。"""
    from app.services import mobile_relay_desktop_client as relay

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", _CaptureCodexService)
    relay._execute_task(
        {
            "task_id": "wo-1",
            "kind": "codex.invoke",
            "created_by_user_id": 7,
            "payload": {
                "message": "新增 RELAY_OK.md",
                "context": {
                    "client_surface": "ai_group",
                    "mode": "code",
                    "work_order_id": "wo-1",
                },
            },
        }
    )
    ctx = _CaptureCodexService.captured
    assert ctx.get("force_cli_direct") is True
    assert ctx.get("mode") == "code"
    assert ctx.get("client_surface") == "ai_group"


def test_execute_task_freechat_strips_mode_but_still_forces_cli(monkeypatch):
    """自由聊天面下发 mode=code 仍剥离(交回分类器,避免'你好'被当任务)，但仍强制本地 CLI(不派 Para)。"""
    from app.services import mobile_relay_desktop_client as relay

    monkeypatch.setattr(relay, "CodexSuperEmployeeService", _CaptureCodexService)
    relay._execute_task(
        {
            "task_id": "chat-1",
            "kind": "codex.invoke",
            "created_by_user_id": 7,
            "payload": {"message": "你好", "context": {"mode": "code"}},
        }
    )
    ctx = _CaptureCodexService.captured
    assert ctx.get("force_cli_direct") is True
    assert "mode" not in ctx


@pytest.mark.parametrize(
    ("root_name", "expected_removed"),
    [("xcagi-wt-stale-1", 0), ("xcmax_product_scratch/stale-1", 1)],
)
def test_gc_removes_stale_keeps_fresh(monkeypatch, tmp_path, root_name, expected_removed):
    """工作区 GC：仅清理超期 scratch，保留任务 worktree 和近期目录。"""
    import time as _t

    from app.services import mobile_relay_desktop_client as relay

    monkeypatch.setattr(relay.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("XCAGI_RELAY_WORKSPACE_GC_MAX_AGE_SEC", "100")
    stale = tmp_path / root_name
    fresh = tmp_path / "xcagi-wt-fresh-2"
    stale.mkdir(parents=True)
    fresh.mkdir()
    old = _t.time() - 9999
    import os as _os

    _os.utime(stale, (old, old))

    removed = relay._gc_orphan_workspaces()
    assert removed == expected_removed
    assert stale.exists() == (expected_removed == 0)
    assert fresh.exists()


def test_complete_relay_task_writes_elapsed_and_error_code(monkeypatch):
    """回写 /complete 的 result 带 elapsed_seconds；blocked 结果带 error_code/error_message。"""
    from app.services import mobile_relay_desktop_client as relay

    posted = {}

    class _Resp:
        def raise_for_status(self):
            return None

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, **k):
            posted["url"] = url
            posted["json"] = json
            return _Resp()

    monkeypatch.setattr(
        relay,
        "_execute_task",
        lambda task: {"_relay_status": "blocked", "error": "未执行命令，未修改文件。"},
    )
    monkeypatch.setattr(relay.httpx, "Client", _Client)
    relay._complete_relay_task({"task_id": "t-1"}, "relay-1", "tok", "https://xiu-ci.com/fhd-api/")
    body = posted["json"]
    assert body["status"] == "blocked"
    assert "elapsed_seconds" in body["result"]
    assert body["result"]["error_code"] == "blocked"
    assert body["result"]["error_message"] == "未执行命令，未修改文件。"
