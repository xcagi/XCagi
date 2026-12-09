from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from modstore_server.public_action_board import (
    _clean_public_text,
    build_public_action_board,
    build_trajectory,
    write_public_action_board,
)


def test_clean_public_text_strips_paths_and_priority():
    raw = "**P0** 修复 `FHD/app/foo.py` 标题契约"
    out = _clean_public_text(raw)
    assert "P0" not in out
    assert "FHD/" not in out
    assert "修复" in out


def test_build_public_board_has_no_internal_fields(monkeypatch):
    monkeypatch.setenv("MODSTORE_ACTION_ITEMS_KEEP_LOW_SIGNAL", "1")
    from sqlalchemy import text

    from modstore_server.digest_action_items import (
        ensure_table,
        parse_and_store_action_items,
    )
    from modstore_server.models import get_engine

    ensure_table()
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM daily_action_items"))

    parse_and_store_action_items(
        day="2026-07-21",
        record_id=9101,
        patches_markdown="""
## [worker-a] Worker A · v1
- scope：`FHD/secret/path.py`
- **P0** 修复公开看板脱敏回归：不得泄露路径
""",
        updates_markdown="""
## [worker-a] Worker A · v1
- **P1** 推进官网工作目标公开只读展示
""",
        rt_version="1.0.0.0",
    )
    board = build_public_action_board(day="2026-07-21")
    blob = json.dumps(board, ensure_ascii=False)
    assert "scope_path" not in blob
    assert "FHD/" not in blob
    assert board["readonly"] is True
    assert board["breakpoints"]["summary"]["total"] >= 1
    assert board["goals"]["summary"]["total"] >= 1
    assert all("title" in it for it in board["breakpoints"]["items"])
    # 岗位 employee_id 可公开（用于公司大厅映射），但仍禁止路径类内部字段
    assert all(it.get("employee_id") for it in board["breakpoints"]["items"])
    traj = board.get("trajectory") or []
    assert len(traj) >= 1
    assert all("ts" in x and "text" in x and "href" in x for x in traj)


def test_build_trajectory_empty_when_no_items():
    traj = build_trajectory([], [])
    assert traj == []


def test_verified_strategic_goal_is_visible_with_loop_linkage(monkeypatch):
    from modstore_server import public_action_board

    monkeypatch.setattr(public_action_board, "_calendar_today", lambda: "2026-07-29")
    monkeypatch.setattr(
        public_action_board,
        "verified_strategic_goal_items",
        lambda limit=100: [
            {
                "title": "实现创始人退出日常运营",
                "priority": "P1",
                "status": "in_progress",
                "status_label": "进行中",
                "line": "P-S",
                "line_label": "软件线",
                "owner": "Para · 变更评审员",
                "employee_id": "change-request-auditor",
                "kind": "update",
                "day": "2026-07-29",
                "updated_at": "2026-07-29T06:00:00+00:00",
                "ts": "06:00",
                "source": "verified_strategic_council",
                "goal_id": "goal-founder-autonomy",
                "loop_run_id": "loop-founder-autonomy",
                "para_task_id": "para-founder-autonomy",
                "receipt_id": "council-founder-autonomy",
            }
        ],
    )

    board = build_public_action_board()

    assert board["day"] == "2026-07-29"
    assert board["day_stale"] is False
    assert board["goals"]["summary"]["total"] >= 1
    goal = next(
        item for item in board["goals"]["items"] if item.get("goal_id") == "goal-founder-autonomy"
    )
    assert goal["loop_run_id"] == "loop-founder-autonomy"
    assert goal["para_task_id"] == "para-founder-autonomy"
    trajectory = next(
        item for item in board["trajectory"] if item.get("goal_id") == "goal-founder-autonomy"
    )
    assert trajectory["source"] == "verified_strategic_council"


def test_write_public_action_board_corp_root(tmp_path, monkeypatch):
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(tmp_path))
    corp = tmp_path / "成都修茈科技有限公司"
    monkeypatch.setenv("MODSTORE_PUBLIC_OUTPUT_ROOT", str(corp))
    corp.mkdir(parents=True)
    out = write_public_action_board(day=None)
    assert out["ok"] is True
    target = corp / "download-action-board.json"
    assert target.is_file()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["schema"] == "xcagi.public_action_board/v1"
    assert isinstance(data.get("trajectory"), list)


def test_public_visuals_prefer_live_action_board_api():
    company_root = Path(__file__).resolve().parents[2]
    script = (company_root / "world-will.js").read_text(encoding="utf-8")
    assert script.index("fetchBoard('/api/public/action-board'") < script.index(
        "fetchBoard('/download-action-board.json'"
    )
    assert "payload.data" in script


def test_home_trajectory_uses_only_live_github_updates_and_refreshes():
    company_root = Path(__file__).resolve().parents[2]
    script = (company_root / "world-will-ticker.js").read_text(encoding="utf-8")
    page = (company_root / "index.html").read_text(encoding="utf-8")
    assert "/api/public/action-board?source=github" in script
    assert "data.trajectory_source!=='github_recent_updates'" in script
    assert "download-action-board.json" not in script
    assert "产品进展暂未同步" in script
    assert "最近已核验的研发记录" in script
    assert "window.setTimeout(refresh, delay)" in script
    assert "existing.outerHTML = html" in script
    assert "world-will-ticker.js?v=20261209board1176" in page


def test_recent_trajectory_uses_real_update_times_and_explicit_merge_evidence():
    from modstore_server.public_action_board import _github_issue_projection

    def row(number, updated_at, **extra):
        return {
            "number": number,
            "title": f"Work {number}",
            "state": "open",
            "updated_at": updated_at,
            "labels": [],
            **extra,
        }

    rows = [
        row(1, "2026-12-07T09:00:00Z"),
        row(2, "2026-12-07T10:00:00Z", pull_request={}) | {"state": "closed"},
        row(3, "2026-12-07T12:00:00Z", pull_request={"merged_at": "2026-12-07T11:00:00Z"})
        | {"state": "closed"},
        row(3, "2026-12-07T08:00:00Z", pull_request={}),
        row(4, "invalid"),
        row(5, "2026-12-07T20:30:00+08:00") | {"state": "closed"},
        row(6, "2026-12-07T13:00:00Z", pull_request={}),
    ]
    data = _github_issue_projection([rows[0]], recent_rows=rows)
    assert data["source"] == "github_issues"
    assert data["trajectory_source"] == "github_recent_updates"
    assert [item["number"] for item in data["trajectory"]] == [6, 5, 3, 2, 1]
    assert [item["status"] for item in data["trajectory"]] == [
        "open",
        "closed",
        "merged",
        "closed",
        "open",
    ]
    assert data["trajectory"][2]["href"].endswith("/pull/3")
    assert data["trajectory"][1]["href"].endswith("/issues/5")
    assert data["trajectory"][1]["ts"] == "12-07 12:30 UTC"
    assert data["goals"]["summary"]["total"] == 1
    assert _github_issue_projection([], recent_rows=[])["trajectory"] == []


def test_recent_github_fetch_is_anonymous_and_bounded():
    import asyncio

    import httpx

    from modstore_server.public_action_board import _fetch_public_github_recent_updates

    calls = []

    def handle(request):
        calls.append(request)
        assert dict(request.url.params) == {
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": "100",
            "page": "1",
        }
        assert request.headers.get("Authorization") is None
        return httpx.Response(200, json=[{"number": 1, "pull_request": {}}])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await _fetch_public_github_recent_updates(client)

    assert asyncio.run(run()) == [{"number": 1, "pull_request": {}}]
    assert len(calls) == 1


def test_public_github_issue_board_partitions_only_open_issues():
    from modstore_server.public_action_board import _github_issue_projection

    def issue(number, labels, **extra):
        return {
            "number": number,
            "title": f"Issue {number}",
            "state": "open",
            "labels": [{"name": name} for name in labels],
            **extra,
        }

    data = _github_issue_projection(
        [
            issue(1, ["bug", "enhancement"]),
            issue(2, ["enhancement"]),
            issue(3, []),
            issue(4, ["BUG"]),
            issue(5, ["bug"], state_override=True) | {"state": "closed"},
            issue(6, ["bug"], pull_request={}),
            issue(7, ["bugfix"], assignees=[{"login": "worker"}]),
            issue(1, ["bug"]),
        ]
    )
    assert [item["number"] for item in data["breakpoints"]["items"]] == [1, 4]
    assert [item["number"] for item in data["goals"]["items"]] == [2, 3, 7]
    assert data["breakpoints"]["summary"]["total"] == 2
    assert data["goals"]["summary"] == {"total": 3, "assigned": 1, "unassigned": 2}
    assert data["source"] == "github_issues"
    assert data["goals"]["items"][2]["href"].endswith("/issues/7")


def test_public_github_issue_fetch_paginates():
    import asyncio

    import httpx

    from modstore_server.public_action_board import _fetch_public_github_issues

    pages = []

    def handle(request):
        page = int(request.url.params["page"])
        pages.append(page)
        assert request.url.params["state"] == "open"
        assert request.headers.get("Authorization") is None
        return httpx.Response(
            200, json=[{"number": n} for n in (range(1, 101) if page == 1 else range(101, 103))]
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await _fetch_public_github_issues(client)

    assert len(asyncio.run(run())) == 102
    assert pages == [1, 2]


def test_download_issue_pages_do_not_fallback_to_digest():
    company_root = Path(__file__).resolve().parents[2]
    script = (company_root / "download-action-board.js").read_text(encoding="utf-8")
    assert "/api/public/action-board?source=github" in script
    assert "payload.data.source !== 'github_issues'" in script
    assert "download-action-board.json" not in script
    for name, board in (
        ("download-goals.html", "goals"),
        ("download-breakpoints.html", "breakpoints"),
    ):
        page = (company_root / name).read_text(encoding="utf-8")
        assert f'data-board="{board}"' in page
        assert "download-action-board.js?v=20261209board1176" in page


def test_public_github_board_stale_then_recover(monkeypatch):
    import asyncio
    import time

    import httpx

    from modstore_server import public_action_board as board

    async def run():
        monkeypatch.setattr(board, "_github_issue_lock", asyncio.Lock())
        monkeypatch.setattr(board, "_github_issue_cache", None)
        monkeypatch.setattr(board, "_github_issue_expires", 0.0)
        monkeypatch.setattr(board, "_github_issue_retry_at", 0.0)
        calls = []

        async def fetch(client):
            calls.append(1)
            if len(calls) == 2:
                raise httpx.ConnectError("offline")
            return [
                {
                    "number": len(calls),
                    "state": "open",
                    "title": "public issue",
                    "labels": [{"name": "bug"}],
                }
            ]

        async def fetch_recent(client):
            return [
                {
                    "number": len(calls),
                    "state": "open",
                    "title": "public update",
                    "updated_at": "2026-12-07T12:00:00Z",
                }
            ]

        monkeypatch.setattr(board, "_fetch_public_github_issues", fetch)
        monkeypatch.setattr(board, "_fetch_public_github_recent_updates", fetch_recent)
        first = await board.build_public_github_issue_board()
        assert first["trajectory"][0]["number"] == 1
        assert first["stale"] is False
        monkeypatch.setattr(board, "_github_issue_expires", time.monotonic() - 1)
        stale = await board.build_public_github_issue_board()
        assert stale["stale"] is True
        assert stale["generated_at"] == first["generated_at"]
        assert stale["breakpoints"]["items"] == first["breakpoints"]["items"]
        assert stale["trajectory"] == first["trajectory"]
        assert (await board.build_public_github_issue_board())["stale"] is True
        assert len(calls) == 2
        monkeypatch.setattr(board, "_github_issue_retry_at", 0.0)
        recovered = await board.build_public_github_issue_board()
        assert recovered["stale"] is False
        assert recovered["breakpoints"]["items"][0]["number"] == 3
        assert recovered["trajectory"][0]["number"] == 3

    asyncio.run(run())


@pytest.mark.parametrize("timeout_kind", ["transport", "overall"])
def test_public_github_board_recent_timeout_keeps_issue_lists_and_recovers(
    monkeypatch, timeout_kind
):
    import asyncio
    import time

    import httpx

    from modstore_server import public_action_board as board

    async def run():
        deadline = None
        original_timeout = asyncio.timeout

        def remember_timeout(seconds):
            nonlocal deadline
            deadline = original_timeout(seconds)
            return deadline

        if timeout_kind == "overall":
            monkeypatch.setattr(board.asyncio, "timeout", remember_timeout)
        monkeypatch.setattr(board, "_github_issue_lock", asyncio.Lock())
        monkeypatch.setattr(board, "_github_issue_cache", None)
        monkeypatch.setattr(board, "_github_issue_expires", 0.0)
        monkeypatch.setattr(board, "_github_issue_retry_at", 0.0)
        issue_calls = 0
        recent_calls = 0

        async def fetch_issues(client):
            nonlocal issue_calls
            issue_calls += 1
            return [{"number": 1, "state": "open", "title": "public", "labels": []}]

        async def fetch_recent(client):
            nonlocal recent_calls
            recent_calls += 1
            if recent_calls == 1:
                if timeout_kind == "overall":
                    assert deadline is not None
                    deadline.reschedule(asyncio.get_running_loop().time())
                    await asyncio.sleep(0)
                raise httpx.ReadTimeout("recent activity slow")
            return [
                {
                    "number": 9,
                    "state": "closed",
                    "title": "real merged work",
                    "updated_at": "2026-12-09T10:00:00Z",
                    "pull_request": {"merged_at": "2026-12-09T09:00:00Z"},
                }
            ]

        monkeypatch.setattr(board, "_fetch_public_github_issues", fetch_issues)
        monkeypatch.setattr(board, "_fetch_public_github_recent_updates", fetch_recent)

        started_at = time.monotonic()
        degraded = await board.build_public_github_issue_board()
        assert degraded["stale"] is False
        assert degraded["trajectory_status"] == "unavailable"
        assert degraded["trajectory"] == []
        assert degraded["breakpoints"]["summary"]["total"] == 0
        assert degraded["goals"]["summary"]["total"] == 1
        assert degraded["goals"]["items"][0]["number"] == 1
        assert (
            started_at + board._GITHUB_ISSUE_CACHE_TTL
            <= board._github_issue_expires
            <= time.monotonic() + board._GITHUB_ISSUE_CACHE_TTL
        )

        cached = await board.build_public_github_issue_board()
        assert cached["trajectory_status"] == "unavailable"
        assert issue_calls == 1

        monkeypatch.setattr(board, "_github_issue_expires", 0.0)
        recovered = await board.build_public_github_issue_board()
        assert recovered["trajectory_status"] == "available"
        assert recovered["trajectory"][0]["number"] == 9
        assert recovered["stale"] is False
        assert recent_calls == 2

    asyncio.run(run())


@pytest.mark.parametrize("status", [401, 403, 404])
def test_public_github_board_recent_visibility_errors_are_not_degraded(monkeypatch, status):
    import asyncio

    import httpx
    import pytest

    from modstore_server import public_action_board as board

    async def run():
        monkeypatch.setattr(board, "_github_issue_lock", asyncio.Lock())
        monkeypatch.setattr(board, "_github_issue_cache", None)
        monkeypatch.setattr(board, "_github_issue_expires", 0.0)
        monkeypatch.setattr(board, "_github_issue_retry_at", 0.0)

        async def fetch_issues(client):
            return [{"number": 1, "state": "open", "title": "public", "labels": []}]

        async def fetch_recent(client):
            response = httpx.Response(
                status, request=httpx.Request("GET", board._GITHUB_ISSUES_URL)
            )
            response.raise_for_status()

        monkeypatch.setattr(board, "_fetch_public_github_issues", fetch_issues)
        monkeypatch.setattr(board, "_fetch_public_github_recent_updates", fetch_recent)
        with pytest.raises(httpx.HTTPStatusError):
            await board.build_public_github_issue_board()
        assert board._github_issue_cache is None

    asyncio.run(run())


def test_public_github_board_never_serves_stale_on_visibility_loss_or_expiry(monkeypatch):
    import asyncio
    import time

    import httpx
    import pytest

    from modstore_server import public_action_board as board

    async def run():
        monkeypatch.setattr(board, "_github_issue_lock", asyncio.Lock())
        monkeypatch.setattr(board, "_github_issue_cache", None)
        monkeypatch.setattr(board, "_github_issue_expires", 0.0)
        monkeypatch.setattr(board, "_github_issue_retry_at", 0.0)

        async def fetch_ok(client):
            return [{"number": 1, "state": "open", "title": "public", "labels": []}]

        async def fetch_recent(client):
            return []

        monkeypatch.setattr(board, "_fetch_public_github_recent_updates", fetch_recent)
        for status in (401, 403, 404, 410, 503):
            monkeypatch.setattr(board, "_fetch_public_github_issues", fetch_ok)
            await board.build_public_github_issue_board()
            expiry = time.monotonic() - (1000 if status == 503 else 1)
            monkeypatch.setattr(board, "_github_issue_expires", expiry)

            async def fetch_failed(client):
                response = httpx.Response(
                    status, request=httpx.Request("GET", board._GITHUB_ISSUES_URL)
                )
                response.raise_for_status()

            monkeypatch.setattr(board, "_fetch_public_github_issues", fetch_failed)
            with pytest.raises(httpx.HTTPStatusError):
                await board.build_public_github_issue_board()
            assert board._github_issue_cache is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("stage", "failure", "limited", "stale"),
    [
        ("open_issues", httpx.ReadTimeout("private input"), False, False),
        ("open_issues", 403, True, True),
        ("recent_updates", 403, True, False),
        ("open_issues", 403, False, False),
        ("projection", ValueError("private input"), False, False),
    ],
)
def test_public_github_failure_logs_correlate_with_http_response(
    monkeypatch,
    caplog,
    stage,
    failure,
    limited,
    stale,
):
    import asyncio
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from modstore_server import public_action_board as board
    from modstore_server.api.middleware import request_id_middleware
    from modstore_server.public_action_board_api import router
    from modstore_server.structured_logging import StructuredJsonFormatter

    async def fail(client):
        if isinstance(failure, Exception):
            raise failure
        response = httpx.Response(
            failure,
            headers={"X-RateLimit-Remaining": "0"} if limited else {},
            text="private response",
            request=httpx.Request("GET", "https://example.org/private-query"),
        )
        response.raise_for_status()

    async def ok(client):
        return []

    def bad_projection(*args, **kwargs):
        raise failure

    monkeypatch.setattr(board, "_github_issue_lock", asyncio.Lock())
    monkeypatch.setattr(board, "_github_issue_retry_at", 0)
    monkeypatch.setattr(board, "_github_issue_expires", time.monotonic() - 1)
    cached = {"generated_at": "fixture"} if isinstance(failure, int) else None
    monkeypatch.setattr(board, "_github_issue_cache", cached)
    monkeypatch.setattr(
        board, "_fetch_public_github_issues", fail if stage == "open_issues" else ok
    )
    monkeypatch.setattr(
        board, "_fetch_public_github_recent_updates", fail if stage == "recent_updates" else ok
    )
    if stage == "projection":
        monkeypatch.setattr(board, "_github_issue_projection", bad_projection)

    app = FastAPI()
    app.middleware("http")(request_id_middleware)
    app.include_router(router)
    headers = {"X-Request-Id": "board-1176"} if limited else {}
    with TestClient(app) as client:
        result = client.get("/api/public/action-board?source=github", headers=headers)
    assert result.status_code == 200
    fresh_issues = stage == "recent_updates" and limited
    if fresh_issues:
        data = result.json()["data"]
        assert result.json()["ok"] is True
        assert data["stale"] is False
        assert data["generated_at"] != "fixture"
        assert data["trajectory_status"] == "unavailable"
        assert data["trajectory"] == []
    elif stale:
        assert result.json()["data"] == {"generated_at": "fixture", "stale": True}
    else:
        assert result.json() == {"ok": False, "error": "github_issues_unavailable", "data": None}
    [record] = [item for item in caplog.records if item.name == board.__name__]
    entry = json.loads(StructuredJsonFormatter().format(record))
    rid = result.headers["X-Request-Id"]
    assert rid and entry["request_id"] == rid
    message = entry["message"]
    assert f"request_id={rid} stage={stage}" in message
    category = type(failure).__name__ if isinstance(failure, Exception) else "HTTPStatusError"
    status = failure if isinstance(failure, int) else None
    disposition = "fresh_issues" if fresh_issues else "stale" if stale else "unavailable"
    assert f"error={category} status={status} rate_limited={limited} cache={disposition}" in message
    assert "private" not in message


def test_world_will_goal_panel_and_count_share_github_issue_projection():
    company_root = Path(__file__).resolve().parents[2]
    script = (company_root / "world-will.js").read_text(encoding="utf-8")
    board = (company_root / "download-action-board.js").read_text(encoding="utf-8")
    page = (company_root / "world-will.html").read_text(encoding="utf-8")
    assert "world-will.js?v=20261209board1176" in page
    assert '<details class="customer-technical-details" id="technical-records">' in page
    assert 'id="hall-customer-progress"' in page
    assert 'id="hall-customer-team"' in page
    assert "/api/public/action-board?source=github" in script
    assert "/api/public/action-board?source=github" in board
    assert "data.source !== 'github_issues'" in script
    assert "STATE.goalBoard = null" in script
    assert "GitHub Issue 暂不可用" in script
    assert "最近已验证数据" in script
    assert "STATE.goalBoard.goals.items.length" in script
    assert "items.slice(0, 12)" in script
    assert "https://github.com/xcagi/XCagi/issues/" in script
    assert "board.goals" not in script
    assert "goals_total" not in script
    assert "window.setInterval(loadGoals, 60000)" in script
    assert "window.setTimeout(refresh, data.stale ? 30000 : 60000)" in board
