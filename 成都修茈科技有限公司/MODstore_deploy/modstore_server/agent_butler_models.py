"""Request model and progress-step schema for Butler orchestration."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from modstore_server.all_hands_policy import MAX_ALL_HANDS_EMPLOYEES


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
    list_kinds: Optional[List[str]] = Field(
        None, description="默认 patches"
    )
    priorities: Optional[List[str]] = Field(
        None, description="如 P0,P1"
    )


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
                part.get("type") == "text" and isinstance(part.get("text"), str)
                and set(part) == {"type", "text"}
            ):
                if len(part["text"]) > 16000:
                    raise HTTPException(413, "单条咨询内容过长")
                text_size += len(part["text"])
            elif (
                part.get("type") == "image_url" and isinstance(part.get("image_url"), dict)
                and set(part) == {"type", "image_url"}
                and set(part["image_url"]) == {"url"}
            ):
                url = part["image_url"].get("url")
                if not isinstance(url, str) or not re.match(r"^data:image/(?:jpeg|png|webp|gif);base64,", url, re.I):
                    raise HTTPException(422, "仅支持直接上传的图片")
                image_count += 1
                image_size += len(url)
            else:
                raise HTTPException(422, "咨询消息格式不正确")
    if text_size > 64000 or image_size > 7 * 1024 * 1024 or image_count > 1:
        raise HTTPException(413, "本轮咨询内容过大，请精简问题或图片")
