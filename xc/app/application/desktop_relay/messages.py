"""Pure relay message interpretation and terminal-result policy."""

from __future__ import annotations

import re
from typing import Any

_BRANCH_TOKEN_RE = re.compile("[A-Za-z0-9][A-Za-z0-9._/-]{0,179}")

_MERGE_TEXT_MARKERS = ("合并", "merge")

_DIFF_TEXT_MARKERS = ("diff", "查看改动", "看改动")

_DISCARD_TEXT_MARKERS = ("discard", "丢弃", "删除分支", "废弃")

_FAILURE_BODY_MARKERS = (
    "BLOCKED",
    "blocked",
    "未完成",
    "无法完成",
    "不能完成",
    "没有完成",
    "执行失败",
    "失败：",
    "验证未通过",
    "合并有冲突",
    "merge conflict",
    "无改动可提交",
    "未产生可提交改动",
    "先不动代码",
    "只给出执行方案",
    "仅提供方案",
    "不能执行命令",
    "不能执行",
    "不能读工作区",
    "不能读取工作区",
    "不能跑测试",
    "未跑测试",
    "没有跑测试",
    "权限不足",
    "没有真实执行",
    "没有实际改动",
    "未修改文件",
    "无测试证据",
    "没有测试证据",
    "正在搜索",
    "正在实现",
    "正在处理",
    "正在执行",
    "搜索代码库",
    "我只出",
    "只出验收口径",
    "只出风险",
    "只出收口",
    "仅做验收",
    "仅做风险",
    "仅做收口",
    "仅做分析",
    "待回写",
    "等待回写",
    "❌",
)

_EXECUTION_MESSAGE_MARKERS = (
    "修复",
    "修改",
    "提交",
    "部署",
    "发布",
    "打包",
    "实现",
    "开发",
    "添加",
    "新增",
    "更新",
    "删除",
    "改造",
    "优化",
    "测试",
    "验收",
    "构建",
    "编译",
    "安装",
    "合并",
    "bug",
    "功能",
    "页面",
    "接口",
    "代码",
    "apk",
    "branch",
    "merge",
)

_FAILED_STATUSES = {"failed", "error", "merge_conflict", "cancelled"}

_BLOCKED_STATUSES = {"blocked", "timeout"}

_COMPLETED_STATUSES = {"completed", "done", "merged"}


READ_ONLY_GIT_KINDS = frozenset({"git.diff", "git.diff.structured", "git.log"})


class GitOperationNeedsConfirmation(ValueError):
    """The desktop has no unambiguous structured write request for this action."""


def _git_op_from_message(
    payload: dict[str, Any], message: str
) -> tuple[str, dict[str, Any]] | None:
    """Legacy chat shortcuts can only select a read operation."""
    text = str(message or "").strip()
    lowered = text.lower()
    aliases = {str(payload[k]).strip() for k in ("git_op", "op") if payload.get(k)}
    if not any(alias.startswith("git.") for alias in aliases):
        aliases = set()
    if aliases and (len(aliases) != 1 or not aliases <= READ_ONLY_GIT_KINDS):
        raise GitOperationNeedsConfirmation
    context = payload.get("context")
    selected = payload.get("branch") or (context.get("branch") if isinstance(context, dict) else "")
    source = str(payload.get("source_branch") or "").strip()
    if aliases or any(marker in lowered for marker in _DIFF_TEXT_MARKERS):
        # Read only from a structured branch selection or the original legacy
        # SOURCE_..._TARGET marker. Never derive a write target from prose.
        branch = source or _extract_branch_after(text, "SOURCE_", "_TARGET")
        if aliases or _text_mentions_branch_op(text, lowered):
            branch = branch or str(selected or "").strip()
        if branch:
            return (next(iter(aliases), "git.diff"), {**payload, "branch": branch, "message": text})
    mentions_write = any(
        marker in lowered for marker in (*_MERGE_TEXT_MARKERS, *_DISCARD_TEXT_MARKERS)
    )
    if mentions_write and (
        source
        or selected
        or _text_mentions_branch_op(text, lowered)
        or "git" in lowered
        or "/" in text
        or "_target" in lowered
    ):
        raise GitOperationNeedsConfirmation
    return None


def _confirmed_git_payload(kind: str, payload: dict[str, Any]) -> bool:
    if kind in READ_ONLY_GIT_KINDS:
        return True
    # The phone's explicit Git controls send the action in the queue kind and
    # the selected branch in the sealed payload. Chat text cannot confirm one.
    branch = payload.get("branch")
    return (
        isinstance(branch, str)
        and bool(branch.strip())
        and all(not payload.get(key) for key in ("message", "body", "prompt", "task"))
        and all(payload.get(key) in (None, "", kind) for key in ("git_op", "op"))
        and payload.get("source_branch") in (None, "", branch)
    )


def _text_mentions_branch_op(text: str, lowered: str) -> bool:
    return any(
        marker in text or marker in lowered
        for marker in (
            "合并分支",
            "这个分支",
            "当前分支",
            "待合并分支",
            "merge branch",
            "current branch",
            "source branch",
            "target branch",
            "查看分支",
            "丢弃分支",
            "删除分支",
        )
    )


def _extract_branch_after(text: str, prefix: str, suffix: str) -> str:
    pattern = re.compile(
        f"{re.escape(prefix)}(?P<branch>[A-Za-z0-9._/-]+?){re.escape(suffix)}",
        re.IGNORECASE,
    )
    match = pattern.search(text)
    return _trim_branch_token(match.group("branch")) if match else ""


def _extract_target_branch(text: str) -> str:
    match = re.search("TARGET(?:_CURRENT)?_(?P<branch>[A-Za-z0-9._/-]+)", text, re.IGNORECASE)
    return _trim_branch_token(match.group("branch")) if match else ""


def _extract_merge_source(text: str) -> str:
    match = re.search(
        "(?:合并|merge)\\s+(?:分支\\s*)?(?P<branch>[A-Za-z0-9._/-]+)", text, re.IGNORECASE
    )
    return _trim_branch_token(match.group("branch")) if match else ""


def _extract_merge_target(text: str) -> str:
    match = re.search(
        "(?:到|至|into|->)\\s*(?:分支\\s*)?(?P<branch>[A-Za-z0-9._/-]+)",
        text,
        re.IGNORECASE,
    )
    return _trim_branch_token(match.group("branch")) if match else ""


def _trim_branch_token(value: str) -> str:
    branch = str(value or "").strip().strip("，,。.;；")
    for marker in (
        "_CHECK",
        "_IF",
        "_RUN",
        "_REPORT",
        "_DO",
        "_SAFE",
        "_STATUS",
        "_FIRST",
        "_THEN",
    ):
        idx = branch.upper().find(marker)
        if idx > 0:
            branch = branch[:idx]
            break
    match = _BRANCH_TOKEN_RE.search(branch)
    return match.group(0) if match else ""


def _classify_terminal_result(
    row: dict[str, Any],
    *,
    message: str,
    request_id: str = "",
    task_id: str = "",
    work_order: bool = False,
) -> tuple[bool, str, str]:
    statuses = {str(row.get(key) or "").strip().lower() for key in ("status", "task_status")} - {""}
    body = next(
        (
            value.strip()
            for key in ("body", "summary", "message")
            if isinstance(value := row.get(key), str) and value.strip()
        ),
        "",
    )
    observed_request = str(row.get("dispatch_request_id") or row.get("request_id") or "").strip()
    observed_task = str(row.get("task_id") or "").strip()
    if (request_id and observed_request != request_id) or (task_id and observed_task != task_id):
        return False, "blocked", "执行回执与原请求或任务不一致，请核对原任务"
    if statuses & _FAILED_STATUSES:
        return False, "failed", _terminal_error_summary(body, "执行端回写失败")
    if statuses & _BLOCKED_STATUSES:
        return False, "blocked", _terminal_error_summary(body, "执行端回写阻塞")
    if row.get("role") not in (None, "", "assistant"):
        return False, "blocked", "缺少执行端回复，请核对原任务"
    if statuses - _COMPLETED_STATUSES or not body:
        return False, "blocked", "原任务尚无有效终态回执，请核对执行端"
    if _body_indicates_unfinished(body):
        relay_status = "failed" if _body_indicates_failed(body) else "blocked"
        return (
            False,
            relay_status,
            _terminal_error_summary(body, "执行端回写显示未完成"),
        )
    if work_order or _message_requires_execution_evidence(message):
        receipt = row.get("development_receipt")
        if not (
            request_id
            and observed_request == request_id
            and statuses
            and isinstance(receipt, dict)
            and receipt.get("request_id") == request_id
            and receipt.get("verified") is True
            and receipt.get("published") is True
            and isinstance(receipt.get("branch"), str)
            and receipt["branch"].strip()
        ):
            return False, "blocked", "缺少与原任务匹配的宿主执行及验证回执，请核对原任务"
    return True, "completed", ""


def _body_indicates_unfinished(body: str) -> bool:
    if not body:
        return False
    compact = body.replace(" ", "")
    return any(
        marker in body or marker.replace(" ", "") in compact for marker in _FAILURE_BODY_MARKERS
    )


def _body_indicates_failed(body: str) -> bool:
    return any(
        marker in body
        for marker in (
            "失败",
            "failed",
            "合并有冲突",
            "merge conflict",
            "验证未通过",
            "❌",
            "error",
            "Error",
        )
    )


def _message_requires_execution_evidence(message: str) -> bool:
    text = str(message or "").lower()
    return any(marker.lower() in text for marker in _EXECUTION_MESSAGE_MARKERS) or bool(
        re.search(
            r"^(?:(?:can|could) you\s+)?(?:please\s+)?(?:fix|implement|edit|update|delete|build|deploy|commit|push|run tests?)\b",
            text.strip(),
        )
    )


def _terminal_error_summary(body: str, fallback: str) -> str:
    for line in body.splitlines():
        clean = line.strip().strip("-*# ")
        if clean:
            return clean[:500]
    return fallback


def _terminal_codex_message(
    messages: list[dict[str, Any]], *, request_id: str, task_id: str
) -> dict[str, Any] | None:
    for row in messages[::-1]:
        if str(row.get("role") or "").strip().lower() != "assistant":
            continue
        kind = str(row.get("kind") or "").strip().lower()
        if not (kind.endswith("_result") or kind.endswith("_direct")):
            continue
        row_request = str(row.get("dispatch_request_id") or row.get("request_id") or "").strip()
        row_task = str(row.get("task_id") or "").strip()
        if request_id and row_request != request_id:
            continue
        if task_id and row_task != task_id:
            continue
        if str(row.get("body") or "").strip():
            return row
    return None


def _extract_tool_calls(assistant: dict[str, Any], tool_label: str) -> list[dict[str, Any]]:
    """Project the host's verification and publication stages for the phone timeline."""
    receipt = assistant.get("development_receipt")
    if not isinstance(receipt, dict) or not (
        receipt.get("verified") is True and receipt.get("published") is True
    ):
        return []
    branch = str(receipt.get("branch") or "").strip()
    if (
        not branch
        or not receipt.get("request_id")
        or (
            receipt["request_id"]
            != assistant.get("dispatch_request_id", assistant.get("request_id"))
        )
    ):
        return []
    return [
        {
            "action": "cli_run",
            "icon": "terminal",
            "label": f"{tool_label} CLI 执行",
            "detail": "宿主执行开发任务",
        },
        {
            "action": "verify",
            "icon": "check",
            "label": "验证通过",
            "detail": branch,
            "success": True,
        },
        {
            "action": "push",
            "icon": "upload",
            "label": "推送分支",
            "detail": branch,
            "success": True,
        },
    ]
