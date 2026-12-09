"""employee_collab_reporter 单测：部门映射 / 线程幂等 / 去重 / mentions=[] 无副作用 / 行动条目聚合。

conftest 已把 DB 指向临时 SQLite（``MODSTORE_DB_PATH``）；这里显式 ``init_db()`` 建表。
"""

from __future__ import annotations

import pytest

from modstore_server import employee_collab_reporter as reporter
from modstore_server.models import (
    EmployeeCollabMessage,
    EmployeeCollabThread,
    EmployeeExecutionMetric,
    EmployeeSuggestion,
    User,
    get_session_factory,
    init_db,
)
from modstore_server.services.employee import (
    ManagementDispatchRequired,
    require_store_execution_id,
)


@pytest.fixture(autouse=True)
def _db():
    init_db()
    yield


def _count(model) -> int:
    sf = get_session_factory()
    with sf() as s:
        return int(s.query(model).count())


def test_dept_for_employee_known_and_fallback():
    assert reporter._dept_for_employee("top-architect") == "ops_acquisition"
    # 跨部门取插入序首个：daily-orchestrator 先出现在 prod_web
    assert reporter._dept_for_employee("daily-orchestrator") == "prod_web"
    assert reporter._dept_for_employee("totally-unknown") == "company"
    assert reporter._dept_for_employee("") == "company"


@pytest.mark.parametrize(
    ("retired_id", "owner_id"),
    [
        ("fhd-core-maintainer", "top-architect"),
        ("modstore-backend-api", "top-architect"),
        ("llm-ops-engineer", "daily-orchestrator"),
    ],
)
def test_retired_sources_remain_unmapped_and_require_host_handoff(retired_id, owner_id):
    assert reporter._dept_for_employee(retired_id) == "company"
    with pytest.raises(ManagementDispatchRequired) as exc:
        require_store_execution_id(retired_id)
    assert exc.value.status_code == 410
    assert exc.value.detail["employee_id"] == owner_id
    assert exc.value.detail["management_skill_id"] == retired_id


def test_get_or_create_dept_thread_idempotent():
    tid1 = reporter.get_or_create_dept_thread("prod_software")
    tid2 = reporter.get_or_create_dept_thread("prod_software")
    assert tid1 and tid1 == tid2
    sf = get_session_factory()
    with sf() as s:
        row = s.get(EmployeeCollabThread, tid1)
        assert row is not None
        assert row.title == reporter._stable_thread_title("prod_software")
        assert "dept=prod_software" in row.title


def test_report_dedupe_and_no_suggestion_side_effect():
    before_sugg = _count(EmployeeSuggestion)
    out1 = reporter.report_staged_change(
        staged_id=777, branch="auto/daily-z", files=5, pr_url="https://x/pr/9"
    )
    assert out1["ok"] and not out1["skipped"]
    out2 = reporter.report_staged_change(
        staged_id=777, branch="auto/daily-z", files=5, pr_url="https://x/pr/9"
    )
    assert out2["skipped"] is True
    # mentions=[] 绝不能衍生 collab_mention 建议
    assert _count(EmployeeSuggestion) == before_sugg
    sf = get_session_factory()
    with sf() as s:
        msg = (
            s.query(EmployeeCollabMessage)
            .filter(EmployeeCollabMessage.payload_json.like('%"staged|777"%'))
            .first()
        )
        assert msg is not None
        assert msg.sender_employee_id == "daily-orchestrator"
        assert msg.mentions_json == "[]"
        assert "staged|777" in msg.payload_json


def test_report_action_items_groups_per_employee(monkeypatch):
    canned = [
        {
            "employee_id": "top-architect",
            "employee_label": "总架构师",
            "priority": "P0",
            "kind": "patch",
            "text": "修复 A",
        },
        {
            "employee_id": "top-architect",
            "employee_label": "总架构师",
            "priority": "P1",
            "kind": "update",
            "text": "补文档 B",
        },
        {
            "employee_id": "daily-orchestrator",
            "employee_label": "日常协调员",
            "priority": "P2",
            "kind": "update",
            "text": "更新运行记录 C",
        },
        {
            "employee_id": "daily-orchestrator",
            "employee_label": "日常协调员",
            "priority": "P2",
            "kind": "update",
            "text": "已关闭项不应汇报",
            "status": "closed",
        },
        {
            "employee_id": "",
            "priority": "P0",
            "kind": "patch",
            "text": "无主条目应跳过",
        },
    ]
    monkeypatch.setattr(
        "modstore_server.digest_action_items.list_action_items",
        lambda **kw: canned,
    )
    out = reporter.report_action_items(day="2026-06-22", record_id=42)
    assert out["ok"] and out["employees"] == 2
    assert out["posted"] == 2
    # 再跑 → 全部去重
    out2 = reporter.report_action_items(day="2026-06-22", record_id=42)
    assert out2["posted"] == 0 and out2["skipped"] == 2
    # 发送者落到正确部门线程
    architect_thread = reporter.get_or_create_dept_thread("ops_acquisition")
    orchestrator_thread = reporter.get_or_create_dept_thread("prod_web")
    assert architect_thread != orchestrator_thread
    sf = get_session_factory()
    with sf() as s:
        msg = (
            s.query(EmployeeCollabMessage)
            .filter(EmployeeCollabMessage.payload_json.like('%"actions|2026-06-22|top-architect"%'))
            .first()
        )
        assert msg is not None
        assert msg.thread_id == architect_thread
        assert msg.sender_employee_id == "top-architect"
        assert "共 2 项" in msg.content
        orchestrator_msg = (
            s.query(EmployeeCollabMessage)
            .filter(
                EmployeeCollabMessage.payload_json.like('%"actions|2026-06-22|daily-orchestrator"%')
            )
            .first()
        )
        assert orchestrator_msg is not None
        assert orchestrator_msg.thread_id == orchestrator_thread
        assert orchestrator_msg.sender_employee_id == "daily-orchestrator"
        assert "共 1 项" in orchestrator_msg.content
        assert "已关闭项不应汇报" not in orchestrator_msg.content


@pytest.mark.parametrize(
    ("employee_id", "expected_dept"),
    [("daily-orchestrator", "prod_web"), ("llm-ops-engineer", "company")],
)
def test_report_execution_metric_posts_employee_message(employee_id, expected_dept):
    sf = get_session_factory()
    with sf() as s:
        user = User(
            username=f"metric_user_{employee_id}",
            email=f"metric_{employee_id}@example.local",
            password_hash="x",
        )
        s.add(user)
        s.flush()
        metric = EmployeeExecutionMetric(
            user_id=int(user.id),
            employee_id=employee_id,
            task="检查模型密钥与降级策略",
            status="success",
            duration_ms=123.0,
            llm_tokens=45,
        )
        s.add(metric)
        s.flush()
        metric_id = int(metric.id)
        s.commit()

    out1 = reporter.report_execution_metric(metric_id=metric_id)
    assert out1["ok"] and not out1["skipped"]
    out2 = reporter.report_execution_metric(metric_id=metric_id)
    assert out2["skipped"] is True

    thread_id = reporter.get_or_create_dept_thread(expected_dept)
    with sf() as s:
        msg = (
            s.query(EmployeeCollabMessage)
            .filter(EmployeeCollabMessage.payload_json.like(f'%"metric|{metric_id}"%'))
            .first()
        )
        assert msg is not None
        assert msg.thread_id == thread_id
        assert msg.sender_employee_id == employee_id
        assert "员工任务完成" in msg.content
        assert "检查模型密钥与降级策略" in msg.content
