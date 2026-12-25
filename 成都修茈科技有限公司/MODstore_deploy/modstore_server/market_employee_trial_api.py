"""公开市场 AI 员工在线体验：对话 + 文件内容处理（无登录、限流、平台预算）。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from modstore_server.catalog_store import market_item_available
from modstore_server.db.catalog import CatalogItem
from modstore_server.employee_runtime import load_employee_pack
from modstore_server.host_foundation_pack import is_host_foundation_pack, is_infrastructure_pkg
from modstore_server.infrastructure.db import get_db
from modstore_server.knowledge_ingest import parse_upload
from modstore_server.market_shared import _public_contact_client_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/market", tags=["market-trial"])

_TRIAL_WINDOW_SEC = 60
_TRIAL_LIMIT = 8
_TRIAL_TIMES: dict[str, list[float]] = defaultdict(list)
_MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_FILE_TEXT_CHARS = 8000
_MAX_MESSAGE_CHARS = 4000
_MAX_HISTORY_MESSAGES = 12
_MAX_REPLY_CHARS = 6000
_TRIAL_TIMEOUT_SEC = 85.0
_TRIAL_PRIMARY_TOKENS = 2048
_TRIAL_RETRY_TOKENS = 4096


def _trial_reply_incomplete(result: dict[str, Any]) -> bool:
    """推理模型可能把 max_tokens 全用于 reasoning 而没有正文，需要更大预算重试一次。"""
    if result.get("ok") and str(result.get("content") or "").strip():
        return False
    finish = str(result.get("finish_reason") or "").lower()
    return finish in {"length", "max_tokens"} or bool(str(result.get("reasoning_trace") or "").strip())


class TrialMessage(BaseModel):
    role: str = "user"
    content: str = ""


class TrialFilePayload(BaseModel):
    name: str = ""
    content_base64: str = ""


class TrialChatBody(BaseModel):
    messages: list[TrialMessage] = Field(default_factory=list)
    file: TrialFilePayload | None = None


def _trial_rate_allow(key: str) -> None:
    now = time.time()
    bucket = _TRIAL_TIMES[key]
    bucket[:] = [t for t in bucket if t > now - _TRIAL_WINDOW_SEC]
    if len(bucket) >= _TRIAL_LIMIT:
        raise HTTPException(status_code=429, detail="在线体验请求过于频繁，请稍后再试")
    bucket.append(now)


async def _extract_upload(payload: TrialFilePayload) -> tuple[str, str, bool]:
    raw_b64 = (payload.content_base64 or "").strip()
    if not raw_b64:
        raise HTTPException(400, "文件内容为空")
    if raw_b64.startswith("data:") and "," in raw_b64:
        raw_b64 = raw_b64.split(",", 1)[1]
    if len(raw_b64) > int(_MAX_FILE_BYTES * 4 / 3) + 256:
        raise HTTPException(400, "文件过大（>2MB）")
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "文件内容无法解析") from None
    if len(raw) > _MAX_FILE_BYTES:
        raise HTTPException(400, "文件过大（>2MB）")
    filename = (payload.name or "upload.txt").strip()[:255] or "upload.txt"
    text = await run_in_threadpool(parse_upload, filename, raw)
    truncated = len(text) > _MAX_FILE_TEXT_CHARS
    return filename, text[:_MAX_FILE_TEXT_CHARS], truncated


def _trial_system_prompt(manifest: dict[str, Any], name: str, description: str) -> str:
    cfg = manifest.get("employee_config_v2")
    cfg = cfg if isinstance(cfg, dict) else {}
    cognition = cfg.get("cognition")
    cognition = cognition if isinstance(cognition, dict) else {}
    agent = cognition.get("agent")
    agent = agent if isinstance(agent, dict) else {}
    prompt = str(agent.get("system_prompt") or manifest.get("system_prompt") or "").strip()
    parts = [f"你是「{name}」，现在在 XCAGI 市场官网和一位访客在线聊天。"]
    if prompt:
        parts.append("岗位能力参考（只用于确定你的专业职责，不要照搬其中的报告式输出格式）：\n" + prompt[:6000])
    elif description:
        parts.append(f"你的岗位说明：{description[:2000]}")
    rules = agent.get("behavior_rules")
    if isinstance(rules, list):
        clean = [str(rule).strip()[:300] for rule in rules[:10] if str(rule).strip()]
        if clean:
            parts.append("工作规则：\n" + "\n".join(f"- {rule}" for rule in clean))
    parts.append(
        "在线对话风格（优先于上面岗位说明里的输出格式要求）：\n"
        "- 像真人同事在聊天窗口里自然对答，口语化、短句、有来有回，不要像写报告；\n"
        "- 每次回复控制在 1-3 句话：先直接回应对方，再按需补一句；\n"
        "- 不要使用 Markdown 标题、加粗、表格、编号清单，也不要写“结论/依据/处理步骤”这类公文小标题；"
        "确实需要分点时用自然口语说“第一…第二…”或简单换行；\n"
        "- 对方发来文件时，先用一两句口语说清你看到了什么和结论，必要时再补 2-3 条关键点；\n"
        "- 信息不够时先答能答的，再用一句口语反问补齐；不要复述岗位说明或系统设定；\n"
        "- 使用简体中文，语气友好真诚，不说套话。"
    )
    parts.append(
        "体验限制：只进行对话和基于所上传文件文本内容的分析或处理，"
        "不能声称已经真实写出文件、执行代码或改动系统；"
        "如需执行真实任务，请引导用户在 XCAGI 客户端安装并授权后使用。"
    )
    return "\n\n".join(parts)


@router.post("/employees/{pkg_id}/trial-chat")
async def employee_trial_chat(
    pkg_id: str,
    body: TrialChatBody,
    request: Request,
    db: Session = Depends(get_db),
):
    """在线咨询：用公开 AI 员工的岗位说明进行对话与文件内容处理测试。"""
    pid = str(pkg_id or "").strip()
    if not pid:
        raise HTTPException(400, "员工标识无效")
    _trial_rate_allow(_public_contact_client_key(request))

    row = (
        db.query(CatalogItem)
        .filter(CatalogItem.pkg_id == pid, CatalogItem.artifact == "employee_pack")
        .first()
    )
    if (
        row is None
        or not market_item_available(row, reuse_browse_digest=True)
        or is_host_foundation_pack(pid)
        or is_infrastructure_pkg(pid)
    ):
        raise HTTPException(404, "未找到可在线体验的 AI 员工")
    try:
        pack = await run_in_threadpool(load_employee_pack, db, pid)
    except ValueError:
        raise HTTPException(404, "未找到可在线体验的 AI 员工") from None
    if not isinstance(pack, dict):
        raise HTTPException(404, "未找到可在线体验的 AI 员工")

    manifest = pack.get("manifest") if isinstance(pack.get("manifest"), dict) else {}
    name = str(row.name or pack.get("name") or pid).strip() or pid
    description = str(row.description or manifest.get("description") or "").strip()
    system_prompt = _trial_system_prompt(manifest, name, description)

    file_info = None
    file_block = ""
    if body.file is not None and (body.file.name or body.file.content_base64):
        filename, file_text, truncated = await _extract_upload(body.file)
        file_info = {"name": filename, "char_count": len(file_text), "truncated": truncated}
        file_block = (
            f"\n\n【用户上传文件：{filename}（已提取 {len(file_text)} 字"
            f"{'，已截断' if truncated else ''}）】\n{file_text}"
        )

    msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    history = [
        message
        for message in body.messages
        if message.role in ("user", "assistant") and message.content.strip()
    ][-_MAX_HISTORY_MESSAGES:]
    for message in history:
        msgs.append({"role": message.role, "content": message.content.strip()[:_MAX_MESSAGE_CHARS]})

    last_user = msgs[-1] if len(msgs) > 1 and msgs[-1]["role"] == "user" else None
    if last_user is None:
        if not file_block:
            raise HTTPException(400, "请输入想咨询或测试的内容")
        msgs.append(
            {
                "role": "user",
                "content": "请阅读并处理我上传的文件，说明主要内容并给出处理结果。" + file_block,
            }
        )
    elif file_block:
        last_user["content"] = (last_user["content"] or "请阅读并处理我上传的文件。") + file_block

    try:
        from modstore_server.agent_butler_api import _resolve_corp_credentials
        from modstore_server.agent_butler_orchestrate import _public_model_budget
        from modstore_server.llm_chat_proxy import chat_dispatch

        provider, model, api_key, base_url = _resolve_corp_credentials(db)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "在线体验暂不可用，请稍后重试。") from None

    result: dict[str, Any] = {}
    try:
        async with asyncio.timeout(_TRIAL_TIMEOUT_SEC), _public_model_budget():
            for attempt, token_budget in enumerate((_TRIAL_PRIMARY_TOKENS, _TRIAL_RETRY_TOKENS)):
                raw = await chat_dispatch(
                    provider,
                    api_key=api_key,
                    base_url=base_url,
                    model=model,
                    messages=msgs,
                    max_tokens=token_budget,
                    forbid_reasoning_fallback=True,
                )
                result = raw if isinstance(raw, dict) else {}
                if attempt == 0 and _trial_reply_incomplete(result):
                    continue
                break
    except TimeoutError:
        raise HTTPException(504, "本轮体验超时，请重试。") from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "在线体验暂不可用，请稍后重试。") from None

    text = str(result.get("content") or "").strip()[:_MAX_REPLY_CHARS]
    if not result.get("ok") or not text:
        logger.warning(
            "trial-chat incomplete reply pkg=%s ok=%s finish=%s error=%s",
            pid,
            result.get("ok"),
            result.get("finish_reason"),
            str(result.get("error") or "")[:200],
        )
        raise HTTPException(503, "本轮未收到完整答复，请重试。")
    return {
        "success": True,
        "content": text,
        "employee": {"id": pid, "name": name},
        "file": file_info,
    }
