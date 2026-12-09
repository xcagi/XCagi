"""Safe chat-visible setup and execution failures shared by legacy and Xiaox runtime migrations."""

from __future__ import annotations

import re
from typing import Any


# Database-driver diagnostics are private, including statements and bound values.
# Do not classify ordinary SQL examples as errors merely because they contain SQL.
_DATABASE_DIAGNOSTIC = re.compile(
    r"(?:\b(?:psycopg2?|sqlalchemy)\.(?:errors|exc)\."
    r"|\b(?:sqlite3|asyncpg)\.(?:[A-Za-z]+Error|exceptions\.)"
    r"|\[\s*(?:SQL|parameters)\s*:|\bsqlalche\.me/e/)",
    re.IGNORECASE,
)
CHAT_DATABASE_ERROR = "CHAT_DATABASE_ERROR"
_CHAT_DATABASE_MESSAGE = "CHAT_DATABASE_ERROR：数据库服务异常，请联系管理员核对。"


def redact_chat_database_errors(value: Any) -> Any:
    """Project recognizable DB error diagnostics, never change execution facts."""
    if isinstance(value, str):
        return _CHAT_DATABASE_MESSAGE if _DATABASE_DIAGNOSTIC.search(value) else value
    if isinstance(value, dict):
        return {key: redact_chat_database_errors(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_chat_database_errors(item) for item in value]
    return value


def chat_database_exception_message(error: Exception) -> str:
    from sqlalchemy.exc import SQLAlchemyError

    if isinstance(error, SQLAlchemyError) or _DATABASE_DIAGNOSTIC.search(str(error)):
        return _CHAT_DATABASE_MESSAGE
    # Unexpected server exceptions must not be copied into a public SSE error.
    return "CHAT_INTERNAL_ERROR：对话执行失败，请联系管理员核对。"


def public_runtime_failure(error: Exception) -> dict[str, Any]:
    """Publish a stable error code, not a private model/token/host exception."""
    from app.application.agent_runtime import configuration

    # No unknown exception is exposed by this helper.
    if not isinstance(error, configuration.RuntimePolicyError):
        raise TypeError("runtime policy error required")
    messages = {
        **configuration._QUALIFICATION_ERRORS,
        "runtime_not_qualified": "运行配置尚未通过核验，请检查模型设置或联系部署管理员。",
        "runtime_configuration_required": "请核对模型设置",
        "runtime_login_required": "当前账号登录已失效，请重新登录后继续原任务。",
        "runtime_account_model_required": "请在模型设置中选择当前账号可用的平台模型或自带密钥模型。",
        "runtime_storage_invalid": "运行验收状态无法读取，请检查本机数据目录权限。",
        "runtime_qualification_in_progress": "当前模型正在完成运行验收，请稍后继续。",
        "runtime_changed": "原任务的模型配置已变化，请恢复原路由后继续；任务和回执已保留。",
        "runtime_platform_unavailable": "平台模型配置暂时无法读取，请检查网络后重试。",
        "runtime_host_unverified": "本机版本身份无法核验，请检查安装包或部署版本记录。",
    }
    error_code = getattr(error, "code", None)
    code = (
        error_code
        if isinstance(error_code, str) and error_code in messages
        else "runtime_not_qualified"
    )
    checks = getattr(error, "checks", {})
    receipt_problem = getattr(error, "receipt_problem", "")
    note = (
        configuration._RECEIPT_PROBLEMS.get(receipt_problem, "")
        if isinstance(receipt_problem, str)
        and code in {"runtime_qualification_receipt_pending", "runtime_qualification_receipt_unknown"}
        else ""
    )
    return {
        "error_code": code,
        "message": messages[code] + note,
        **({"receipt_problem": receipt_problem} if note else {}),
        "checks": {
            name: checks[name]
            for name in configuration.QUALIFICATION_CHECKS
            if isinstance(checks, dict) and checks.get(name) in ("PASS", "FAIL")
        },
    }


# Only host-defined codes are projected into chat prose. Raw failure_reason and
# verification feedback may contain private business data or provider details.
_EXECUTION_FAILURE_MESSAGES = {
    "model_request_timeout": "模型请求超时，本轮未确认任务完成。",
    "llm_timeout": "模型请求超时，本轮未确认任务完成。",
    "model_request_failed": "模型请求失败，本轮未确认任务完成。",
    "model_response_invalid": "模型返回的结果不符合执行要求，本轮未确认任务完成。",
    "rate_limited": "模型或工具服务触发限流，本轮未确认任务完成。",
    "context_window_exceeded": "模型上下文已达到容量限制，本轮未确认任务完成。",
    "model_call_budget_exhausted": "本轮模型调用次数已达到上限，任务尚未完成。",
    "tool_call_budget_exhausted": "本轮工具调用次数已达到上限，任务尚未完成。",
    "runtime_budget_exhausted": "本轮执行预算已用尽，任务尚未完成。",
    "tool_loop_detected": "检测到工具重复调用，已停止继续执行，任务尚未完成。",
    "react_no_progress_exhausted": "原任务没有新的已核验进展，已停止重复恢复。",
    "tool_timeout": "工具执行超时，本轮未确认任务完成。",
    "goal_verification_timeout": "目标核验超时，尚不能确认任务完成。",
    "goal_verification_unavailable": "目标核验服务暂时不可用，尚不能确认任务完成。",
    "goal_verification_required": "原任务目标尚未全部通过核验，不能确认任务完成。",
    "empty_reply": "模型没有返回可交付的正文，本轮回复未完成。",
    "agent_run_internal_error": "Agent 执行出现内部异常，本轮未确认任务完成。",
}
_GENERIC_EXECUTION_TEXT = frozenset(
    {
        "本轮执行未完成",
        "本轮运行尚未完成，未确认任务完成",
        "本轮结果未通过核验，未发布正文",
        "本轮未返回可交付的回复",
        "Agent run 失败",
        "Agent 执行失败，详细信息已记录",
        "agent_run_internal_error",
    }
)


def actionable_execution_failure(
    result: dict[str, Any], *, state: str, text: str
) -> str:
    """Improve only generic terminal failure copy, without changing the receipt."""
    text = redact_chat_database_errors(text)
    if (
        result.get("ok") is not False
        or state not in {"failed", "blocked"}
        or result.get("business_completed") is True
        or result.get("verified_operations") is True
        or result.get("pending_approval")
        or result.get("needs_user_input")
        or result.get("reconciliation_required")
        or result.get("business_receipts")
        or text.strip().rstrip("。") not in _GENERIC_EXECUTION_TEXT
    ):
        return text
    for key in ("error_code", "failure_kind", "exit_status"):
        code = result.get(key)
        if isinstance(code, str) and code in _EXECUTION_FAILURE_MESSAGES:
            return _EXECUTION_FAILURE_MESSAGES[code]
    return text
