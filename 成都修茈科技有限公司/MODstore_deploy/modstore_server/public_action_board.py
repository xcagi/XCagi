"""官网产品下载页公开行动看板（只读、脱敏）。

把 ``daily_action_items`` 导出为公开 JSON（无源码路径、无内部 ID、无写接口），
供 ``/download/breakpoints`` 与 ``/download/goals`` 同源 fetch ``/download-action-board.json``。

SSOT：``kind=patch`` → 断点清单；``kind=update`` → 工作目标。
digest 落库后 / 部署状态回写后调用 ``write_public_action_board`` 刷新快照。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from modstore_server.eventing.request_trace import current_trace_ids
from modstore_server.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS
from modstore_server.public_strategic_goals import verified_strategic_goal_items

logger = logging.getLogger(__name__)

_STATUS_PUBLIC = {
    "open": "待处理",
    "dispatched": "已派发",
    "in_progress": "进行中",
    "merged": "已闭环",
    "closed": "已关闭",
}
_LINE_PUBLIC = {
    "P-W": "网站线",
    "P-S": "软件线",
    "P-App": "移动发布线",
    "S-R": "归档线",
}
_PATH_TICK = re.compile(r"`([^`]*/[^`]*)`")
_CODE_FENCE = re.compile(r"```[\s\S]*?```")
_PRIORITY_MARK = re.compile(r"\*\*P[0-3]\*\*|\bP[0-3]\b")


def _repo_root() -> Path:
    mono = (os.environ.get("XCMAX_MONOREPO_ROOT") or "").strip()
    if mono:
        return Path(mono).expanduser().resolve()
    return Path(__file__).resolve().parents[3]


def _clean_public_text(text: str) -> str:
    s = str(text or "")
    s = _CODE_FENCE.sub("", s)
    s = _PATH_TICK.sub("", s)
    s = _PRIORITY_MARK.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" ·:-")
    if len(s) > 180:
        s = s[:177] + "…"
    return s or "（条目摘要）"


def _public_clock(raw: Any) -> str:
    """从 created_at/updated_at 抽出公开可读时刻（HH:MM），无则空串。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    # 常见：2026-07-16T08:15:22+00:00 / 2026-07-16 08:15:22
    m = re.search(r"(\d{2}):(\d{2})", s)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    return ""


def _public_item(it: Dict[str, Any]) -> Dict[str, Any]:
    status = str(it.get("status") or "open")
    updated = str(it.get("updated_at") or it.get("created_at") or "")
    return {
        "title": _clean_public_text(str(it.get("text") or "")),
        "priority": str(it.get("priority") or "P2"),
        "status": status,
        "status_label": _STATUS_PUBLIC.get(status, status),
        "line": str(it.get("line") or "P-S"),
        "line_label": _LINE_PUBLIC.get(str(it.get("line") or "P-S"), str(it.get("line") or "—")),
        "owner": str(it.get("employee_label") or "AI 员工").strip()[:64] or "AI 员工",
        "employee_id": str(it.get("employee_id") or "").strip()[:80],
        "kind": str(it.get("kind") or ""),
        "day": str(it.get("day") or ""),
        "updated_at": updated[:40],
        "ts": _public_clock(updated),
    }


def _clip_title(title: str, max_len: int = 72) -> str:
    t = (title or "").strip()
    if len(t) <= max_len:
        return t
    return t[: max(0, max_len - 1)] + "…"


def build_trajectory(
    patches: List[Dict[str, Any]],
    updates: List[Dict[str, Any]],
    *,
    limit: int = 24,
) -> List[Dict[str, Any]]:
    """从双看板真实条目生成「世界意志」轨迹；无数据时返回空列表（不造假）。"""
    merged: List[Dict[str, Any]] = []
    for it in patches:
        row = dict(it)
        row["kind"] = row.get("kind") or "patch"
        merged.append(row)
    for it in updates:
        row = dict(it)
        row["kind"] = row.get("kind") or "update"
        merged.append(row)

    if not merged:
        return []

    # 按真实更新时间倒序，避免伪时序
    merged.sort(key=lambda x: str(x.get("updated_at") or x.get("day") or ""), reverse=True)

    out: List[Dict[str, Any]] = []
    n = min(len(merged), max(1, limit))
    for it in merged[:n]:
        kind = str(it.get("kind") or "patch")
        href = "/download/breakpoints" if kind == "patch" else "/download/goals"
        status = str(it.get("status") or "open")
        status_label = str(it.get("status_label") or _STATUS_PUBLIC.get(status, status))
        owner = str(it.get("owner") or "AI 员工")
        line_label = str(it.get("line_label") or "产线")
        title = _clip_title(str(it.get("title") or ""))
        text = f"{status_label} · {owner} · {line_label}：{title}"
        ts = str(it.get("ts") or "") or _public_clock(it.get("updated_at"))
        if not ts and it.get("day"):
            ts = str(it.get("day"))[-5:] if len(str(it.get("day"))) >= 5 else str(it.get("day"))
        out.append(
            {
                "ts": ts or "—",
                "text": text,
                "line": str(it.get("line") or "P-S"),
                "line_label": line_label,
                "status": status,
                "status_label": status_label,
                "kind": kind,
                "href": href,
                "day": str(it.get("day") or ""),
                "owner": owner,
                "employee_id": str(it.get("employee_id") or "").strip()[:80],
                "priority": str(it.get("priority") or "P2"),
                "title": str(it.get("title") or ""),
                "updated_at": str(it.get("updated_at") or "")[:40],
                "goal_id": str(it.get("goal_id") or "")[:128],
                "loop_run_id": str(it.get("loop_run_id") or "")[:128],
                "para_task_id": str(it.get("para_task_id") or "")[:128],
                "source": str(it.get("source") or "daily_action_items")[:64],
            }
        )
    return out


def _calendar_today() -> str:
    """行动板日历日：上海时区，避免 UTC 跨日把大厅 day 粘在昨天。"""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    except BOUNDARY_ERRORS:  # noqa: BLE001
        return datetime.now(UTC).strftime("%Y-%m-%d")


def build_public_action_board(*, day: Optional[str] = None) -> Dict[str, Any]:
    """构建官网可读的双看板快照（patch=断点清单，update=工作目标）。"""
    from modstore_server.digest_action_items import latest_day, list_action_items, stats

    calendar_day = _calendar_today()
    day_stale = False
    try:
        strategic_updates = verified_strategic_goal_items(limit=100)
    except RECOVERABLE_ERRORS:
        logger.exception("public_action_board: verified strategic goals unavailable")
        strategic_updates = []
    strategic_days = sorted(
        {str(item.get("day") or "") for item in strategic_updates if item.get("day")}
    )
    source_day = max(
        [value for value in [latest_day() or "", *strategic_days] if value], default=""
    )
    if day:
        use_day = day
    else:
        # 优先「今天」；今天无条目再回退 latest，并显式标记 stale，禁止静默粘旧日。
        today_any = list_action_items(day=calendar_day, limit=1)
        today_strategic = any(item.get("day") == calendar_day for item in strategic_updates)
        if today_any or today_strategic:
            use_day = calendar_day
        elif source_day:
            use_day = source_day
            day_stale = source_day != calendar_day
        else:
            use_day = calendar_day

    patches_raw = list_action_items(kind="patch", day=use_day, limit=100) if use_day else []
    updates_raw = list_action_items(kind="update", day=use_day, limit=100) if use_day else []
    patches = [_public_item(x) for x in patches_raw]
    updates = [
        *[_public_item(x) for x in updates_raw],
        *[item for item in strategic_updates if item.get("day") == use_day],
    ]
    p_stats = stats(kind="patch", day=use_day) if use_day else {}
    u_stats = stats(kind="update", day=use_day) if use_day else {}

    def _sum(s: Dict[str, Any], extras: List[Dict[str, Any]]) -> Dict[str, Any]:
        by_p = s.get("by_priority") or {}
        extra_done = sum(1 for item in extras if item.get("status") in {"merged", "closed"})
        total = int(s.get("total") or 0) + len(extras)
        done = int(s.get("done") or 0) + extra_done
        by_line = dict(s.get("by_line") or {})
        for item in extras:
            line = str(item.get("line") or "P-S")
            by_line[line] = int(by_line.get(line) or 0) + 1
        return {
            "total": total,
            "done": done,
            "completion_rate": round((done / total) * 100, 1) if total else 0.0,
            "p0": int(by_p.get("P0") or 0)
            + sum(1 for item in extras if item.get("priority") == "P0"),
            "p1_p2": int(by_p.get("P1") or 0)
            + int(by_p.get("P2") or 0)
            + sum(1 for item in extras if item.get("priority") in {"P1", "P2"}),
            "by_line": by_line,
        }

    return {
        "schema": "xcagi.public_action_board/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "day": use_day,
        "calendar_day": calendar_day,
        "day_stale": day_stale,
        "readonly": True,
        "note": "公开只读进度看板；不含源码路径与内部标识。",
        "breakpoints": {
            "title": "断点清单",
            "kind": "patch",
            "summary": _sum(p_stats, []),
            "items": patches,
        },
        "goals": {
            "title": "工作目标",
            "kind": "update",
            "summary": _sum(
                u_stats,
                [item for item in strategic_updates if item.get("day") == use_day],
            ),
            "items": updates,
        },
        "trajectory": build_trajectory(patches, updates),
    }


def public_board_targets() -> List[Path]:
    isolated_output = (os.environ.get("MODSTORE_PUBLIC_OUTPUT_ROOT") or "").strip()
    if isolated_output:
        return [Path(isolated_output).expanduser().resolve() / "download-action-board.json"]
    root = _repo_root()
    targets = [
        root / "成都修茈科技有限公司" / "download-action-board.json",
        root
        / "成都修茈科技有限公司"
        / "MODstore_deploy"
        / "market"
        / "public"
        / "download-action-board.json",
        root / "FHD" / "MODstore" / "market" / "public" / "download-action-board.json",
    ]
    # 生产 nginx live root（常为 /opt/xcmax/current 的 symlink）
    for raw in (
        "/root/成都修茈科技有限公司",
        "/opt/xcmax/current/成都修茈科技有限公司",
    ):
        try:
            live = Path(raw)
            if live.is_dir():
                targets.append(live.resolve() / "download-action-board.json")
        except OSError:
            pass
    extra = (os.environ.get("MODSTORE_PUBLIC_ACTION_BOARD_EXTRA") or "").strip()
    if extra:
        for raw in extra.split(os.pathsep):
            raw = raw.strip()
            if raw:
                targets.append(Path(raw).expanduser())
    # 去重保序
    seen: set[str] = set()
    uniq: List[Path] = []
    for t in targets:
        key = str(t)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)
    return uniq


def write_public_action_board(*, day: Optional[str] = None) -> Dict[str, Any]:
    """写出公开 JSON；失败不抛（不阻断 digest）。"""
    try:
        payload = build_public_action_board(day=day)
    except RECOVERABLE_ERRORS as exc:
        logger.exception("public_action_board: build failed")
        return {"ok": False, "error": str(exc), "written": []}

    written: List[str] = []
    body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    for tgt in public_board_targets():
        try:
            parent = tgt.parent
            if not parent.is_dir():
                continue
            tgt.write_text(body, encoding="utf-8")
            written.append(str(tgt))
        except BOUNDARY_ERRORS:  # noqa: BLE001
            logger.exception("public_action_board: write failed %s", tgt)
    logger.info(
        "public_action_board: day=%s patch=%s update=%s written=%s",
        payload.get("day"),
        (payload.get("breakpoints") or {}).get("summary", {}).get("total"),
        (payload.get("goals") or {}).get("summary", {}).get("total"),
        len(written),
    )
    try:
        from modstore_server.public_company_hall import write_public_company_hall

        # The single public hall snapshot always represents the current business day.
        write_public_company_hall()
    except RECOVERABLE_ERRORS:
        logger.exception("public_action_board: company hall refresh failed")
    return {
        "ok": True,
        "day": payload.get("day"),
        "written": written,
        "payload": payload,
    }


# The two public issue lists share one anonymous GitHub read. Never use a
# privileged token here: the repository may later become private.
_GITHUB_ISSUES_URL = "https://api.github.com/repos/xcagi/XCagi/issues"
_GITHUB_ISSUE_URL = "https://github.com/xcagi/XCagi/issues/"
_GITHUB_ISSUE_CACHE_TTL = 300.0
_GITHUB_ISSUE_MAX_AGE = 900.0
_GITHUB_ISSUE_RETRY_DELAY = 30.0
_github_issue_lock = asyncio.Lock()
_github_issue_cache: Optional[Dict[str, Any]] = None
_github_issue_expires = 0.0
_github_issue_retry_at = 0.0


def _github_recent_trajectory(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Project recent public GitHub updates, not inferred AI execution events."""
    by_number: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        number = row.get("number")
        state = row.get("state")
        title = row.get("title")
        if type(number) is not int or number <= 0 or state not in {"open", "closed"}:
            continue
        if not isinstance(title, str) or not title.strip():
            continue
        raw_time = row.get("updated_at")
        if not isinstance(raw_time, str):
            continue
        try:
            updated = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
            if updated.tzinfo is None:
                continue
            updated = updated.astimezone(UTC)
        except ValueError:
            continue
        is_pr = "pull_request" in row
        pr = row.get("pull_request")
        merged_at = pr.get("merged_at") if isinstance(pr, dict) else None
        # A closed PR without explicit merge evidence is only closed.
        status_label = "开放" if state == "open" else "已关闭"
        status = state
        if is_pr and state == "closed" and isinstance(merged_at, str) and merged_at:
            try:
                merge_time = datetime.fromisoformat(merged_at.replace("Z", "+00:00"))
                if merge_time.tzinfo is not None:
                    status_label = "已合并"
                    status = "merged"
            except ValueError:
                pass
        kind = "PR" if is_pr else "Issue"
        title = _clip_title(title, 120)
        entry = {
            "number": number,
            "kind": kind,
            "status": status,
            "status_label": status_label,
            "title": title,
            "text": f"{kind} #{number} · {status_label} · {title}",
            "updated_at": updated.isoformat(),
            "ts": updated.strftime("%m-%d %H:%M UTC"),
            "href": f"https://github.com/xcagi/XCagi/{'pull' if is_pr else 'issues'}/{number}",
            "source": "github_recent_updates",
        }
        previous = by_number.get(number)
        if previous is None or entry["updated_at"] > previous["updated_at"]:
            by_number[number] = entry
    return sorted(by_number.values(), key=lambda item: item["updated_at"], reverse=True)[:24]


def _github_issue_projection(
    rows: List[Dict[str, Any]], *, recent_rows: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    patches: List[Dict[str, Any]] = []
    goals: List[Dict[str, Any]] = []
    seen: set[int] = set()
    for row in rows:
        if "pull_request" in row or row.get("state") != "open":
            continue
        number = row.get("number")
        labels = row.get("labels")
        if type(number) is not int or number <= 0 or not isinstance(labels, list):
            raise ValueError("invalid GitHub issue metadata")
        if number in seen:
            continue
        seen.add(number)
        names = []
        for label in labels:
            if not isinstance(label, dict) or not isinstance(label.get("name"), str):
                raise ValueError("invalid GitHub issue label")
            names.append(label["name"])
        normalized = {name.strip().casefold() for name in names}
        is_bug = "bug" in normalized
        owners = [
            owner["login"]
            for owner in row.get("assignees") or []
            if isinstance(owner, dict) and isinstance(owner.get("login"), str)
        ]
        item = {
            "number": number,
            "title": str(row.get("title") or ""),
            "labels": names,
            "priority": next((p.upper() for p in ("p0", "p1", "p2", "p3") if p in normalized), ""),
            "kind": "patch" if is_bug else "update",
            "status": "open",
            "status_label": "开放",
            "owner": "、".join(owners),
            "updated_at": str(row.get("updated_at") or ""),
            "href": _GITHUB_ISSUE_URL + str(number),
        }
        (patches if is_bug else goals).append(item)

    def board(title: str, kind: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        assigned = sum(bool(item["owner"]) for item in items)
        return {
            "title": title,
            "kind": kind,
            "summary": {
                "total": len(items),
                "assigned": assigned,
                "unassigned": len(items) - assigned,
            },
            "items": items,
        }

    return {
        "schema": "xcagi.public_github_issue_board/v1",
        "source": "github_issues",
        "generated_at": datetime.now(UTC).isoformat(),
        "readonly": True,
        "breakpoints": board("断点清单", "patch", patches),
        "goals": board("工作目标", "update", goals),
        "trajectory_source": "github_recent_updates",
        "trajectory_status": "available" if recent_rows is not None else "unavailable",
        "trajectory": _github_recent_trajectory(recent_rows or []),
    }


async def _fetch_public_github_issues(client: httpx.AsyncClient) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    # The REST issues collection also contains PRs; the projection removes
    # those. Fetch every page before reporting totals or rendering either list.
    for page in range(1, 101):
        response = await client.get(
            _GITHUB_ISSUES_URL,
            params={
                "state": "open",
                "sort": "updated",
                "direction": "desc",
                "per_page": 100,
                "page": page,
            },
        )
        response.raise_for_status()
        batch = response.json()
        if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
            raise ValueError("invalid GitHub issue response")
        rows.extend(batch)
        if len(batch) < 100:
            return rows
    raise ValueError("GitHub issue pagination limit exceeded")


async def _fetch_public_github_recent_updates(client: httpx.AsyncClient) -> List[Dict[str, Any]]:
    # The first page is the latest 100 updates, including both issues and PRs.
    # This is a bounded activity window, not a total or an execution audit.
    response = await client.get(
        _GITHUB_ISSUES_URL,
        params={"state": "all", "sort": "updated", "direction": "desc", "per_page": 100, "page": 1},
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid GitHub recent updates response")
    return rows


def _github_issue_transient(exc: Exception) -> bool:
    """Permit bounded stale public data only for known transient failures."""
    if isinstance(exc, (httpx.TransportError, TimeoutError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return (
            status == 429
            or 500 <= status <= 599
            or (
                status == 403
                and (
                    exc.response.headers.get("X-RateLimit-Remaining") == "0"
                    or "Retry-After" in exc.response.headers
                )
            )
        )
    return False


async def build_public_github_issue_board() -> Dict[str, Any]:
    """Share a short-lived public cache; never substitute internal digest data."""
    global _github_issue_cache, _github_issue_expires, _github_issue_retry_at
    async with _github_issue_lock:
        now = time.monotonic()
        if _github_issue_cache is not None and now < _github_issue_expires:
            return _github_issue_cache
        stale_until = _github_issue_expires + (_GITHUB_ISSUE_MAX_AGE - _GITHUB_ISSUE_CACHE_TTL)
        if _github_issue_cache is not None and now < stale_until and now < _github_issue_retry_at:
            return {**_github_issue_cache, "stale": True}
        stage = "open_issues"
        try:
            async with asyncio.timeout(15.0):
                async with httpx.AsyncClient(
                    timeout=10.0,
                    follow_redirects=False,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "XCAGI-public-issue-board",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                ) as client:
                    rows = await _fetch_public_github_issues(client)
                    stage = "recent_updates"
                    try:
                        recent_rows = await _fetch_public_github_recent_updates(client)
                    except (httpx.HTTPError, TimeoutError) as exc:
                        # The complete open-issue lists are independent of the
                        # optional activity ticker. Degrade only transient
                        # activity failures; visibility and payload errors fail
                        # the whole board below.
                        if not _github_issue_transient(exc):
                            raise
                        now = time.monotonic()
                        if _github_issue_cache is not None and now < stale_until:
                            # Preserve the existing bounded stale snapshot contract
                            # when one is available; otherwise retain the fresh,
                            # complete open-issue lists without the activity ticker.
                            raise
                        recent_rows = None
                        logger.warning(
                            "public GitHub recent activity unavailable; issue lists retained "
                            "error=%s status=%s",
                            type(exc).__name__,
                            (
                                exc.response.status_code
                                if isinstance(exc, httpx.HTTPStatusError)
                                else None
                            ),
                        )
                stage = "projection"
                data = _github_issue_projection(rows, recent_rows=recent_rows)
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            now = time.monotonic()
            transient = _github_issue_transient(exc)
            stale_cache = _github_issue_cache if transient and now < stale_until else None
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            request_id, _ = current_trace_ids()
            # The HTTP middleware also accepts client-supplied correlation IDs.
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id):
                request_id = ""
            logger.warning(
                "public GitHub issue board upstream failure request_id=%s stage=%s error=%s "
                "status=%s rate_limited=%s cache=%s",
                request_id or "-",
                stage,
                type(exc).__name__,
                status,
                transient and status in (403, 429),
                "stale" if stale_cache is not None else "unavailable",
                extra={"request_id": request_id or None},
            )
            if stale_cache is not None:
                _github_issue_retry_at = now + _GITHUB_ISSUE_RETRY_DELAY
                return {**stale_cache, "stale": True}
            # Fail closed on authorization/visibility changes, invalid data,
            # or expired snapshots. Never read the private engineering token.
            _github_issue_cache = None
            _github_issue_expires = 0.0
            _github_issue_retry_at = 0.0
            raise
        data["stale"] = False
        _github_issue_cache = data
        cache_ttl = (
            30.0 if data.get("trajectory_status") == "unavailable" else _GITHUB_ISSUE_CACHE_TTL
        )
        _github_issue_expires = time.monotonic() + cache_ttl
        _github_issue_retry_at = 0.0
        return data
