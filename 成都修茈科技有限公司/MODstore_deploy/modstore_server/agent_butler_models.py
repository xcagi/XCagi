"""Butler request models, progress steps, and conversation reply validation."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from modstore_server.all_hands_policy import MAX_ALL_HANDS_EMPLOYEES
from modstore_server.operational_errors import RECOVERABLE_ERRORS


def butler_orchestrate_steps() -> List[Dict[str, Any]]:
    return [
        {"id": "snapshot", "label": "备份快照", "status": "pending", "message": None},
        {"id": "plan", "label": "规划改动", "status": "pending", "message": None},
        {
            "id": "vibe",
            "label": "vibe-coding 改写",
            "status": "pending",
            "message": None,
        },
        {"id": "validate", "label": "服务端校验", "status": "pending", "message": None},
        {"id": "complete", "label": "完成", "status": "pending", "message": None},
    ]


class ButlerOrchestrateBody(BaseModel):
    target_type: str = Field(..., description="'mod' | 'workflow' | 'employee'")
    target_id: str = Field(..., min_length=1, max_length=256)
    brief: str = Field(..., min_length=3, max_length=8000)
    scope: Optional[str] = Field(
        None,
        description="auto | manifest | backend | frontend | workflow_graph | employee_prompt",
    )
    focus_paths: Optional[List[str]] = None
    with_snapshot: bool = True
    provider: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=128)


class ButlerMessageDTO(BaseModel):
    role: str
    content: Any


class ButlerChatDTO(BaseModel):
    messages: List[ButlerMessageDTO]
    conversation_id: Optional[int] = None
    page_context: Optional[str] = Field(None, max_length=4000)
    max_tokens: Optional[int] = Field(None, ge=1, le=8000)
    request_id: Optional[str] = Field(None, min_length=1, max_length=160)


class CorpChatDTO(BaseModel):
    messages: List[ButlerMessageDTO] = Field(..., min_length=1, max_length=30)
    page_id: Optional[str] = Field(None, max_length=64)
    page_context: Optional[str] = Field(None, max_length=3500)
    max_tokens: Optional[int] = Field(2048, ge=1, le=4096)
    visitor_id: Optional[str] = Field(None, max_length=80)
    visitor_label: Optional[str] = Field(None, max_length=64)


class CorpTtsDTO(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    voice: Optional[str] = Field(None, max_length=64)


class CorpTranslateDTO(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)
    target: str = Field("en", max_length=8)


class ButlerActionDTO(BaseModel):
    route: str = ""
    action: str
    args: Optional[Dict[str, Any]] = None
    risk: str = "low"
    status: str = "success"


class ButlerSkillActiveDTO(BaseModel):
    is_active: bool


class CsSsotRetrieveDTO(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    top_k: int = 5


class CorpIntakeFillDTO(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    current_draft: Optional[Dict[str, Any]] = None
    page_summary: Optional[str] = Field(None, max_length=3500)
    advisor_context: Optional[str] = Field(None, min_length=1, max_length=24000)


class AllHandsReportDTO(BaseModel):
    """``POST /api/agent/butler/all-hands-report`` 入参。

    - ``employee_ids`` 为空时，从 ``duty_roster`` ∩ ``catalog`` 取全集；
    - ``with_research`` 控制是否做联网 + GitHub 调研（关掉可加快出报告，但失去
      "上网思考自我优化"那一段的真实根据）；
    - ``max_employees`` / ``concurrency`` 两个上限避免一次把平台 LLM bench 配额
      打爆；
    - ``user_question`` 非空时切到 Q&A 模板：每个员工只针对该问题回答（保留
      manifest_signals / recent_failures / yuangon_pack_excerpt 作为根据）；
    - ``synthesize`` 在 ``user_question`` 模式下默认开启，用 bench LLM 合并
      所有员工的答复，输出一段「数字管家综合答复」。
    """

    employee_ids: Optional[List[str]] = None
    with_research: bool = True
    max_employees: int = Field(8, ge=1, le=MAX_ALL_HANDS_EMPLOYEES)
    concurrency: int = Field(2, ge=1, le=4)
    user_question: Optional[str] = Field(default=None, max_length=600)
    synthesize: bool = True


class DigestVibePrepDTO(BaseModel):
    """``POST .../daily-digests/{id}/vibe-prep/sessions`` 入参。"""

    mode: str = Field("auto", description="auto=轻量快照+合成；manual=逐员工汇报后合成")
    employee_ids: Optional[List[str]] = None
    max_employees: int = Field(52, ge=1, le=MAX_ALL_HANDS_EMPLOYEES)
    concurrency: int = Field(2, ge=1, le=4)


class DigestLineExecuteDTO(BaseModel):
    """``POST .../daily-digests/{id}/line-execute`` 入参（Phase A 或单产线）。"""

    dispatch_line: str = Field(
        "PHASE-A",
        description="PHASE-A（默认，P-S+P-App 补丁）| P-W | P-S | P-App | S-R",
    )
    force: bool = Field(False, description="忽略同 base_version 幂等跳过")
    list_kinds: Optional[List[str]] = Field(None, description="默认 patches")
    priorities: Optional[List[str]] = Field(None, description="如 P0,P1")


def _validate_public_corp_messages(body: CorpChatDTO) -> None:
    """Bound untrusted content before shortcuts, RAG or inference."""
    if not any(message.role == "user" for message in body.messages):
        raise HTTPException(400, "messages 须包含至少一条 user 消息")
    if body.messages[-1].role != "user":
        raise HTTPException(422, "最后一条消息须为访客提问")
    text_size = 0
    image_size = 0
    image_count = 0
    for message in body.messages:
        if message.role not in {"user", "assistant"}:
            raise HTTPException(422, "咨询消息角色不正确")
        content = message.content
        if isinstance(content, str):
            if not content.strip():
                raise HTTPException(422, "消息内容不能为空")
            if len(content) > (24000 if message.role == "assistant" else 16000):
                raise HTTPException(413, "单条咨询内容过长")
            text_size += len(content)
            continue
        if message.role != "user" or not isinstance(content, list) or not 1 <= len(content) <= 5:
            raise HTTPException(422, "咨询消息格式不正确")
        for part in content:
            if not isinstance(part, dict):
                raise HTTPException(422, "咨询消息格式不正确")
            if (
                part.get("type") == "text"
                and isinstance(part.get("text"), str)
                and set(part) == {"type", "text"}
            ):
                if len(part["text"]) > 16000:
                    raise HTTPException(413, "单条咨询内容过长")
                text_size += len(part["text"])
            elif (
                part.get("type") == "image_url"
                and isinstance(part.get("image_url"), dict)
                and set(part) == {"type", "image_url"}
                and set(part["image_url"]) == {"url"}
            ):
                url = part["image_url"].get("url")
                if not isinstance(url, str) or not re.match(
                    r"^data:image/(?:jpeg|png|webp|gif);base64,", url, re.I
                ):
                    raise HTTPException(422, "仅支持直接上传的图片")
                image_count += 1
                image_size += len(url)
            else:
                raise HTTPException(422, "咨询消息格式不正确")
    if text_size > 64000 or image_size > 7 * 1024 * 1024 or image_count > 1:
        raise HTTPException(413, "本轮咨询内容过大，请精简问题或图片")


def _require_complete_butler_reply(
    text: Any, tool_calls: list[dict[str, Any]], finish_reason: Any
) -> None:
    completed = {"stop", "end_turn", "stop_sequence"}
    if tool_calls:
        completed.update({"tool_calls", "function_call"})
    if str(finish_reason or "").lower() not in completed:
        raise RuntimeError("模型回复未完整结束，本轮未完成")
    if not tool_calls and (not isinstance(text, str) or not text.strip()):
        raise RuntimeError("模型未返回有效正文，本轮未完成")


_PUBLIC_DRAFT_MARKER = re.compile(
    r"<\s*/?\s*(?:think|thinking|reasoning|analysis)\b|"
    r"^\s*(?:we need (?:to )?(?:answer|respond|craft|provide)|"
    r"let['’]s craft (?:a |the )?(?:reply|response|answer)|"
    r"analysis\s*:|internal (?:reasoning|thoughts?)\s*:)",
    re.I | re.M,
)

# Incomplete, line-initial variants of the completed markers tested above.
_PUBLIC_DRAFT_STARTS = (
    *(
        f"we need {to}{verb}"
        for to in ("", "to ")
        for verb in ("answer", "respond", "craft", "provide")
    ),
    *(
        f"let's craft {article}{noun}"
        for article in ("", "a ", "the ")
        for noun in ("reply", "response", "answer")
    ),
    "analysis",
    "internal reasoning",
    "internal thought",
    "internal thoughts",
)
_PUBLIC_DRAFT_TAGS = ("think", "thinking", "reasoning", "analysis")
# Python's case-insensitive regex also matches both Turkish forms of I.
_PUBLIC_DRAFT_TRANSLATION = str.maketrans({"İ": "i", "ı": "i", "’": "'"})


def _public_solution_intent(text: str) -> bool:
    """A model may recognize planning language missed by the fast lexical route."""
    try:
        return bool(json.loads(text) == {"intent": "enterprise_plan"})
    except ValueError:
        return False


def _looks_like_public_draft(text: str) -> bool:
    return bool(_PUBLIC_DRAFT_MARKER.search(text))


def public_stream_prefix(pending: str, reasoning: str, *, first: bool) -> str:
    """Release only a prefix that can no longer become a private marker across chunks."""
    if first and pending.startswith("{"):
        # The advisor may route to the semantic planner with an internal JSON object.
        return ""
    if first and pending.startswith("["):
        # Hold potential JSON arrays, but allow a normal opening Markdown link.
        rest = pending[1:].lstrip()
        json_literal = any(
            word.startswith(rest) or rest.startswith(word) for word in ("true", "false", "null")
        )
        if not rest or rest[0] in '["{]-0123456789' or json_literal:
            return ""
    limit = len(pending)
    draft = _PUBLIC_DRAFT_MARKER.search(pending)
    if draft:
        limit = draft.start()
    # Only the final '<' can still grow into a split tag. Earlier completed
    # private tags were detected above; a comparison or <br> can pass now.
    tag = pending.rfind("<")
    if tag >= 0:
        name = (
            pending[tag + 1 :]
            .lstrip()
            .removeprefix("/")
            .lstrip()
            .translate(_PUBLIC_DRAFT_TRANSLATION)
            .casefold()
        )
        if any(candidate.startswith(name) for candidate in _PUBLIC_DRAFT_TAGS):
            limit = min(limit, tag)
    # "Analysis\n   " could still be followed by a colon. Inspect the final
    # non-blank line so whitespace split across transport frames stays private.
    trimmed = pending.rstrip()
    line_start = trimmed.rfind("\n") + 1
    line = trimmed[line_start:].lstrip().translate(_PUBLIC_DRAFT_TRANSLATION).casefold()
    if any(candidate.startswith(line) for candidate in _PUBLIC_DRAFT_STARTS):
        limit = min(limit, line_start)
    if reasoning:
        # Some gateways echo their private reasoning in content. Retain even
        # a split prefix of that trace. Only the final validator may release it.
        anchor = reasoning[:24]
        echo = pending.find(anchor)
        if echo >= 0:
            limit = min(limit, echo)
        for length in range(min(len(pending), len(anchor) - 1), 0, -1):
            if pending.endswith(anchor[:length]):
                limit = min(limit, len(pending) - length)
                break
    return pending[:limit].rstrip()


def _public_reply_looks_cut_off(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    # Code examples can contain literal quotes. A Markdown fence closes only
    # with the same delimiter and at least the opening width.
    fence = ""
    tail = ""
    for line in text.splitlines():
        match = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
        if fence:
            if (
                match
                and match[1][0] == fence[0]
                and len(match[1]) >= len(fence)
                and not match[2].strip()
            ):
                fence = ""
                tail = ""
        elif match and not (match[1][0] == "\x60" and "\x60" in match[2]):
            fence = match[1]
        elif line.strip():
            tail = line
    if fence:
        return True
    tail = re.sub(r"\x60+[^\x60\n]*\x60+", "", tail)
    if tail.rstrip().endswith(("。", "！", "？", ".", "!", "?")):
        return False
    quotes = (("“", "”"), ("「", "」"), ("『", "』"))
    return any(tail.rfind(left) > tail.rfind(right) for left, right in quotes)


def _public_final_answer(response: dict[str, Any]) -> str:
    """Only a completed, public-facing answer may cross the anonymous API boundary."""
    if not response.get("ok"):
        raise RuntimeError("模型未返回可用正文")
    text = response.get("content")
    _require_complete_butler_reply(text, [], response.get("finish_reason"))
    assert isinstance(text, str)  # The completion check rejects every non-string body.
    text = text.strip()
    trace = response.get("reasoning_trace")
    if (
        isinstance(trace, str)
        and trace.strip()
        and (trace.strip() == text or (len(trace.strip()) >= 24 and trace.strip() in text))
    ) or _looks_like_public_draft(text):
        raise RuntimeError("模型返回非正式答复")
    if _public_reply_looks_cut_off(text):
        raise RuntimeError("模型回复在段落中途结束")
    return text


_INTAKE_USER_ROLES = frozenset(
    {"企业负责人", "业务或销售", "运营或行政", "财务", "IT或技术", "其他"}
)

_INTAKE_PRIMARY_GOALS = frozenset(
    {"重复录入太累", "经常出错", "太慢跟不上", "系统各干各的", "想先小试点"}
)

_INTAKE_DIRECTIONS = frozenset({"少做表格单据", "流程更顺", "上AI助手", "和现有系统打通"})

_INTAKE_TIMELINES = frozenset({"2 周内", "1 个月内", "1–3 个月", "季度内", "先评估"})

_INTAKE_BUDGETS = frozenset(
    {
        "1–5 万",
        "5–10 万",
        "10–50 万",
        "50–100 万",
        "5 万以内",
        "5–20 万",
        "20–50 万",
        "50 万以上",
    }
)

_INTAKE_NEED_INTEGRATION = frozenset({"yes", "no"})

_INTAKE_TEXT_LIMITS: Dict[str, int] = {
    "industry": 128,
    "roleSummary": 2000,
    "manualSteps": 4000,
    "painGoals": 2000,
    "sampleDesc": 1000,
    "name": 128,
    "phone": 64,
    "email": 256,
    "company": 256,
    "integrationNote": 500,
    "extraNote": 2000,
}


def _clip_text(val: Any, max_len: int) -> str:
    s = str(val or "").strip()
    return s[:max_len] if s else ""


def _validate_intake_draft(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    if "userRole" in raw:
        v = _clip_text(raw.get("userRole"), 32)
        if v in _INTAKE_USER_ROLES:
            out["userRole"] = v
    if "primaryGoal" in raw:
        v = _clip_text(raw.get("primaryGoal"), 64)
        if v in _INTAKE_PRIMARY_GOALS:
            out["primaryGoal"] = v
    if "directions" in raw:
        dirs = raw.get("directions")
        if isinstance(dirs, list):
            cleaned = []
            for item in dirs[:8]:
                s = _clip_text(item, 64)
                if s in _INTAKE_DIRECTIONS and s not in cleaned:
                    cleaned.append(s)
            if cleaned:
                out["directions"] = cleaned
    if "timeline" in raw:
        v = _clip_text(raw.get("timeline"), 32)
        if v in _INTAKE_TIMELINES:
            out["timeline"] = v
    if "budget" in raw:
        v = _clip_text(raw.get("budget"), 32)
        if v in _INTAKE_BUDGETS:
            out["budget"] = v
    if "needIntegration" in raw:
        v = _clip_text(raw.get("needIntegration"), 8)
        if v in _INTAKE_NEED_INTEGRATION:
            out["needIntegration"] = v
    for key, max_len in _INTAKE_TEXT_LIMITS.items():
        if key in raw:
            v = _clip_text(raw.get(key), max_len)
            if v:
                out[key] = v
    return out


def _parse_intake_llm_json(text: str) -> Dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except RECOVERABLE_ERRORS:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start : end + 1])
                return data if isinstance(data, dict) else {}
            except RECOVERABLE_ERRORS:
                pass
    return {}
