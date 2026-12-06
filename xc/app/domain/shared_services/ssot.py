"""Work Order SSOT backed by shared MODstore events, with a locked local fallback."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.process_lock import exclusive_file_lock

logger = logging.getLogger(__name__)

try:
    import urllib.error
    import urllib.parse
    import urllib.request
except ImportError:  # pragma: no cover - 环境兜底
    urllib = cast(Any, None)


class WorkOrderSourceUnavailable(Exception):
    """共享宿主（市场端 work-order API）不可达或返回异常。"""


_RemoteUnavailable = WorkOrderSourceUnavailable


class _RemoteNotFound(WorkOrderSourceUnavailable):
    """The shared service returned HTTP 404."""


_STORE_DIR = Path(
    os.environ.get("WORK_ORDER_SSOT_DIR")
    or os.environ.get("CAPABILITY_PROPOSAL_DIR")
    or "test_reports"
)
_EVENTS_FILE = _STORE_DIR / "work_orders.jsonl"

_file_lock = threading.Lock()

# 跨进程锁等待上限：超过则失败退出，不静默并发写坏事件流。
_LOCK_TIMEOUT_SECONDS = 60.0

# 状态机常量/折叠/分类等纯逻辑在 work_order_state（app/ 单文件 ≤500 行门禁）；
# 此处显式重导出，保持既有调用面（wo.WO_STATES / classify_track / _fold ...）不变。
from app.domain.shared_services.state import (
    _ALLOWED_TRANSITIONS,
    _OPS_REASONS,  # noqa: F401  (重导出：外部/一致性测试经本模块访问)
    _WO_ID_RE,
    WO_STATES,
    WO_TRACKS,
    _created_context,
    _created_reason,
    _fold,
    _utc_now,
    classify_track,
    derive_wo_id,
)


# ---- 共享持久层（远端优先） ----
# 配置 WORK_ORDER_MARKET_BASE（+ WORK_ORDER_MARKET_TOKEN，缺省 MARKET_ADMIN_TOKEN）
# 后，本模块对工单的读写与判定委托市场端 /api/work-orders（共享 DB），
# 本地 JSONL 仅作不可达时的降级视图；不配置则保持纯本地行为（测试/单仓开发）。
def _remote_base() -> str:
    return (
        str(
            os.environ.get("WORK_ORDER_MARKET_BASE")
            or os.environ.get("WORK_ORDER_MARKET_URL")
            or ""
        )
        .strip()
        .rstrip("/")
    )


def _remote_enabled() -> bool:
    token = str(
        os.environ.get("WORK_ORDER_MARKET_TOKEN") or os.environ.get("MARKET_ADMIN_TOKEN") or ""
    ).strip()
    return bool(_remote_base() and token) and urllib is not None


def _remote_request(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    if urllib is None:  # pragma: no cover - 环境兜底
        raise _RemoteUnavailable()
    base = _remote_base()
    token = str(
        os.environ.get("WORK_ORDER_MARKET_TOKEN") or os.environ.get("MARKET_ADMIN_TOKEN") or ""
    )
    data = json.dumps(body).encode("utf-8") if body is not None else None
    try:
        req = urllib.request.Request(
            f"{base}{path}",
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
            raise _RemoteNotFound() from exc
        logger.warning("work_order remote %s %s unavailable: %s", method, path, exc)
        raise _RemoteUnavailable() from exc
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        logger.warning("work_order remote %s %s bad payload", method, path)
        raise _RemoteUnavailable() from exc
    return parsed if isinstance(parsed, dict) else {}


@contextmanager
def _exclusive_file_lock():
    """同进程线程锁 + 跨进程文件锁（Windows 走 msvcrt，POSIX 走 fcntl）。"""
    with _file_lock:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(
            _STORE_DIR / ".work_orders.lock",
            blocking=True,
            timeout=_LOCK_TIMEOUT_SECONDS,
            reject_symlink=True,
        ):
            yield


def _append_event(event: dict[str, Any]) -> None:
    _STORE_DIR.mkdir(parents=True, exist_ok=True)
    with _EVENTS_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _load_events() -> list[dict[str, Any]]:
    if not _EVENTS_FILE.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        with _EVENTS_FILE.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and _WO_ID_RE.match(str(rec.get("wo_id") or "")):
                    out.append(rec)
    except OSError:
        logger.warning("read work_orders events failed", exc_info=True)
    return out


def _publish_bus_event(wo_id: str, to_state: str, ref: dict[str, Any]) -> None:
    """状态迁移 → NeuroBus（best-effort，主线写入不受总线故障影响）。"""
    try:
        from app.neuro_bus.bus import get_neuro_bus
        from app.neuro_bus.events.events_base import NeuroEvent

        get_neuro_bus().publish(
            NeuroEvent(
                event_type="work_order.transition",
                payload={"wo_id": wo_id, "to_state": to_state, "ref": ref},
                source="work_order_ssot",
            )
        )
    except RECOVERABLE_ERRORS:
        logger.debug("work_order bus publish skipped", exc_info=True)


def _read_remote(require_authority: bool) -> bool:
    enabled = _remote_enabled()
    if require_authority and _remote_base() and not enabled:
        raise WorkOrderSourceUnavailable("Shared work-order source is not configured for access")
    return enabled


def get_work_order(wo_id: str, *, require_authority: bool = False) -> dict[str, Any] | None:
    """按工单 ID 读取物化视图（含完整时间线）。"""
    if not _WO_ID_RE.match(wo_id):
        return None
    if _read_remote(require_authority):
        try:
            remote = _remote_request("GET", f"/api/work-orders/{wo_id}")
            if require_authority and remote.get("wo_id") != wo_id:
                raise WorkOrderSourceUnavailable("Invalid shared work-order detail")
            if remote:
                return remote
        except _RemoteNotFound:
            if require_authority:
                return None
        except _RemoteUnavailable:
            if require_authority:
                raise
            logger.debug("remote work_order lookup skipped", exc_info=True)
    return _fold(_load_events()).get(wo_id)


def list_work_orders(
    status: str | None = None, limit: int = 200, *, require_authority: bool = False
) -> list[dict[str, Any]]:
    """读取共享库工单列表；远端不可用时使用本地降级视图。"""
    bounded_limit = max(1, min(int(limit), 500))
    if _read_remote(require_authority):
        params: dict[str, str | int] = (
            {"limit": bounded_limit, "status": status} if status else {"limit": bounded_limit}
        )
        try:
            remote = _remote_request("GET", f"/api/work-orders?{urllib.parse.urlencode(params)}")
            items = remote.get("items")
            if isinstance(items, list):
                if require_authority and not all(
                    isinstance(item, dict) and item.get("wo_id") for item in items
                ):
                    raise WorkOrderSourceUnavailable("Invalid shared work-order list item")
                return [item for item in items if isinstance(item, dict)]
            if require_authority:
                raise WorkOrderSourceUnavailable("Invalid shared work-order list")
        except _RemoteUnavailable:
            if require_authority:
                raise
            logger.debug("remote work_order list skipped", exc_info=True)
    views = list(_fold(_load_events()).values())
    if status:
        views = [v for v in views if v["status"] == status]
    views.sort(key=lambda v: str(v.get("updated_at") or ""), reverse=True)
    return views[:bounded_limit]


def find_by_issue(issue_number: int) -> dict[str, Any] | None:
    """按 GitHub issue 号反查工单（验收回写用）。"""
    number = int(issue_number)
    if _remote_enabled():
        try:
            remote = _remote_request("GET", f"/api/work-orders/by-issue/{number}")
            if remote:
                return remote
        except _RemoteUnavailable:
            logger.debug("remote by-issue lookup skipped", exc_info=True)
    for view in _fold(_load_events()).values():
        if int(view.get("issue_number") or 0) == number:
            return view
    return None


def upsert_candidate(
    *,
    source: str,
    dedup_key: str,
    reason: str,
    context: dict[str, Any] | None = None,
    evidence_ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """候选需求升级为唯一工单（幂等：同 source+dedup_key 不重复建单）。

    evidence_ref 为可选证据包引用（kind/path/sha256/bytes），并入
    context.evidence_ref 随既有 context 通道流转（远端/本地同构），
    不新增远端 API 顶层字段；仅引用不含用户输入。

    返回 {"wo_id", "created", "status"}。
    """
    src = str(source or "").strip() or "unknown"
    key = str(dedup_key or "").strip()
    if not key:
        return {"wo_id": "", "created": False, "status": "", "reason": "empty_dedup_key"}
    merged_context = dict(context or {})
    if evidence_ref:
        merged_context["evidence_ref"] = evidence_ref
    if _remote_enabled():
        try:
            res = _remote_request(
                "POST",
                "/api/work-orders/candidate",
                {
                    "source": src,
                    "dedup_key": key,
                    "reason": str(reason or ""),
                    "context": merged_context,
                },
            )
            if res.get("wo_id"):
                return {
                    "wo_id": str(res["wo_id"]),
                    "created": bool(res.get("created")),
                    "status": str(res.get("status") or "candidate"),
                    "remote": True,
                }
        except _RemoteUnavailable:
            logger.debug("remote candidate upsert skipped", exc_info=True)
    wo_id = derive_wo_id(key)
    with _exclusive_file_lock():
        existing = _fold(_load_events()).get(wo_id)
        if existing:
            return {"wo_id": wo_id, "created": False, "status": existing["status"]}
        event = {
            "wo_id": wo_id,
            "event": "created",
            "source": src,
            "dedup_key": key,
            "reason": str(reason or ""),
            "context": merged_context,
            "at": _utc_now(),
            "ts_unix": time.time(),
        }
        try:
            _append_event(event)
        except OSError:
            logger.warning("work_order create failed", exc_info=True)
            return {"wo_id": wo_id, "created": False, "status": "", "reason": "write_failed"}
    _publish_bus_event(wo_id, "candidate", {})
    logger.info("work_order created: %s source=%s reason=%s", wo_id, src, reason)
    return {"wo_id": wo_id, "created": True, "status": "candidate"}


def record_transition(
    wo_id: str,
    to_state: str,
    *,
    ref: dict[str, Any] | None = None,
    note: str = "",
    source: str = "mainline",
) -> dict[str, Any]:
    """推进工单状态机。非法迁移拒绝并返回 ok=False（不抛异常，调用方不崩）。"""
    target = str(to_state or "").strip()
    if target not in WO_STATES:
        return {"ok": False, "reason": "unknown_state", "wo_id": wo_id}
    if _remote_enabled():
        try:
            res = _remote_request(
                "POST",
                "/api/work-orders/transition",
                {
                    "wo_id": wo_id,
                    "to_state": target,
                    "ref": ref or {},
                    "note": str(note or "")[:500],
                    "source": str(source or "mainline"),
                },
            )
            if res.get("wo_id") and "ok" in res:
                return {
                    "ok": bool(res.get("ok")),
                    "wo_id": str(res["wo_id"]),
                    "from": str(res.get("from") or ""),
                    "to": str(res.get("to") or ""),
                    "status": str(res.get("status") or ""),
                    "reason": str(res.get("reason") or ""),
                    "remote": True,
                }
        except _RemoteUnavailable:
            logger.debug("remote transition skipped", exc_info=True)
    with _exclusive_file_lock():
        view = _fold(_load_events()).get(wo_id)
        if view is None:
            return {"ok": False, "reason": "unknown_work_order", "wo_id": wo_id}
        current = str(view.get("status") or "")
        if target == current:
            return {"ok": True, "reason": "already_in_state", "wo_id": wo_id, "status": current}
        if target not in _ALLOWED_TRANSITIONS.get(current, frozenset()):
            logger.warning("work_order invalid transition %s: %s -> %s", wo_id, current, target)
            return {
                "ok": False,
                "reason": "invalid_transition",
                "wo_id": wo_id,
                "status": current,
            }
        final_ref = dict(ref or {})
        # 统一 Router：进入 routed 必须携带合法轨道；调用方未给时按建单上下文自动分类
        if target == "routed":
            track = str(final_ref.get("track") or "").strip()
            if track and track not in WO_TRACKS:
                return {"ok": False, "reason": "unknown_track", "wo_id": wo_id, "track": track}
            if not track:
                track = classify_track(
                    source=str(view.get("source") or ""),
                    reason=_created_reason(view),
                    context=_created_context(view),
                )
            final_ref["track"] = track
        event = {
            "wo_id": wo_id,
            "event": "transition",
            "from": current,
            "to": target,
            "ref": final_ref,
            "note": str(note or "")[:500],
            "source": str(source or "mainline"),
            "at": _utc_now(),
            "ts_unix": time.time(),
        }
        try:
            _append_event(event)
        except OSError:
            logger.warning("work_order transition write failed", exc_info=True)
            return {"ok": False, "reason": "write_failed", "wo_id": wo_id}
    _publish_bus_event(wo_id, target, final_ref)
    logger.info("work_order %s: %s -> %s (source=%s)", wo_id, current, target, source)
    return {"ok": True, "wo_id": wo_id, "from": current, "to": target}


def link_issue(
    wo_id: str,
    *,
    issue_number: int,
    issue_url: str,
    track: str = "",
    source: str = "capability_proposal_to_issue",
) -> dict[str, Any]:
    """工单绑定 GitHub issue：candidate → routed。

    ``track`` 为统一 Router 的四类去向之一（WO_TRACKS）；缺省时由
    record_transition 按建单上下文自动分类补入。
    """
    ref: dict[str, Any] = {"issue_number": int(issue_number), "issue_url": str(issue_url or "")}
    if str(track or "").strip():
        ref["track"] = str(track).strip()
    return record_transition(
        wo_id,
        "routed",
        ref=ref,
        note="升级为 GitHub issue",
        source=source,
    )


def record_acceptance_verdict(
    *,
    issue_number: int,
    release_version: str,
    verdict: str,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """市场端回执验收判定落回主线：verifying → closed / reopened。

    由 release-acceptance-closeout 在回写 GitHub issue 后调用；
    issue 未绑定工单时返回 ok=False（不阻塞 issue 回写本身）。

    共享模式（WORK_ORDER_MARKET_BASE）：验收判定委托市场端（服务端权威，
    verifying/released 窗口内才生效，不做复盘补写）；本地模式或市场端
    不可达时走 ``app.domain.shared_services.acceptance`` 的同一套严格判定
    （完成阶段必须由开发/合并/发布证据驱动，回执只做验收判定）。
    """
    if _remote_enabled():
        try:
            res = _remote_request(
                "POST",
                "/api/work-orders/acceptance",
                {
                    "issue_number": int(issue_number),
                    "release_version": str(release_version or ""),
                    "verdict": str(verdict or ""),
                    "evidence": evidence or {},
                },
            )
            if "wo_id" in res:
                return {
                    "ok": bool(res.get("ok")),
                    "wo_id": str(res["wo_id"]),
                    "to": str(res.get("to") or ""),
                    "from": str(res.get("from") or ""),
                    "reason": str(res.get("reason") or ""),
                    "status": str(res.get("status") or ""),
                    "remote": True,
                }
        except _RemoteUnavailable:
            logger.debug("remote acceptance skipped", exc_info=True)
    from app.domain.shared_services.acceptance import (
        record_acceptance_verdict as _impl,
    )

    return _impl(
        issue_number=issue_number,
        release_version=release_version,
        verdict=verdict,
        evidence=evidence,
    )


__all__ = [
    "WO_STATES",
    "WO_TRACKS",
    "classify_track",
    "derive_wo_id",
    "find_by_issue",
    "get_work_order",
    "link_issue",
    "list_work_orders",
    "record_acceptance_verdict",
    "record_transition",
    "upsert_candidate",
]
