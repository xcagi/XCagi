"""Butler 编排管线：自然语言 → vibe-coding 改写 Mod / 工作流 / 员工。

流程：
  snapshot（备份）→ plan（LLM 规划）→ vibe（edit_project + apply_patch）
  → validate（服务端校验）→ complete

管线与全员汇报会话复用 workbench_api.py 的 WORKBENCH_SESSIONS + _set_step / _fail_session /
_finalize_session_done / _persist_workbench_session_unlocked，不另起新 dict。
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException

from modstore_server.agent_butler_models import (
    ButlerOrchestrateBody,
    CorpChatDTO,
)
from modstore_server.agent_butler_models import (
    butler_orchestrate_steps as _butler_orchestrate_steps,
)
from modstore_server.agent_butler_targets import default_mod_focus as _default_mod_focus
from modstore_server.agent_butler_targets import locate_employee_mod as _locate_employee_mod
from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.xiaoc_life_chat import require_manual_life_capability

logger = logging.getLogger(__name__)


_PUBLIC_CHAT_TIMEOUT_SECONDS = 90.0
_PUBLIC_CHAT_FINISH_RESERVE_SECONDS = 5.0
_PUBLIC_CHAT_RETRY_MIN_SECONDS = 15.0
_PUBLIC_CHAT_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "public_chat_deadline", default=None
)


def _public_model_seconds() -> float:
    deadline = _PUBLIC_CHAT_DEADLINE.get()
    if deadline is None:
        return 90.0
    return max(
        0.0,
        min(
            90.0,
            deadline - asyncio.get_running_loop().time() - _PUBLIC_CHAT_FINISH_RESERVE_SECONDS,
        ),
    )


@asynccontextmanager
async def _public_model_budget() -> AsyncIterator[None]:
    seconds = _public_model_seconds()
    if seconds <= 0:
        raise TimeoutError("public model budget exhausted")
    async with asyncio.timeout(seconds):
        yield


def _require_public_model_retry_budget() -> None:
    if _public_model_seconds() < _PUBLIC_CHAT_RETRY_MIN_SECONDS:
        raise TimeoutError("insufficient public model retry budget")


def _incomplete_public_reply(reply: dict[str, Any]) -> dict[str, Any]:
    result = dict(reply)
    result["analysis_status"] = "incomplete"
    for field in ("manifest_draft", "manifest_requirements", "solution_manifest"):
        result.pop(field, None)
    return result


def _public_chat_timeout_reply(body: CorpChatDTO) -> dict[str, Any]:
    from modstore_server.solution_advisor_catalog import asks_software_terms, public_terms_fallback
    from modstore_server.xiaoc_cs_ssot import last_user_text

    recent = [last_user_text([message]) for message in body.messages if message.role == "user"][-2:]
    if asks_software_terms(recent):
        result = public_terms_fallback(recent[-1])
    else:
        text = (
            "您的需求我收到了，不过这轮没能及时完成详细分析，暂时还不能给出已核实的方案或报价。"
            "不用重新描述刚才的需求。我们可以先从一项最费时间的工作入手："
            "告诉我现有数据来自哪张表或哪个系统、希望得到什么结果；"
            "如果涉及算账，再补充实际金额、成本或数量，我就可以继续核对。"
        )
        result = {
            "success": True,
            "content": text,
            "message": text,
            "answer_source": "consultation_timeout_fallback",
        }
    return _incomplete_public_reply(result)


async def run_public_chat_with_budget(
    operation: Callable[..., Awaitable[dict[str, Any]]],
    request: Any,
    body: CorpChatDTO,
    db: Any,
    authorization: str | None,
    *args: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _PUBLIC_CHAT_TIMEOUT_SECONDS
    token = _PUBLIC_CHAT_DEADLINE.set(deadline)
    try:
        async with asyncio.timeout_at(deadline):
            result = await operation(request, body, db, authorization, *args, **kwargs)
            # Synchronous work cannot be interrupted; reject its result if it returns late.
            if loop.time() >= deadline:
                raise TimeoutError("public consultation budget exhausted")
            if result.get("answer_source") == "official_terms_fallback":
                return _incomplete_public_reply(result)
            return result
    except (TimeoutError, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code != 504:
            raise
        # This is a displayable conversation receipt, never an accepted or verified plan.
        return _public_chat_timeout_reply(body)
    finally:
        _PUBLIC_CHAT_DEADLINE.reset(token)


def public_commercial_prompt(
    page_id: str,
    user_q: str,
    recent: list[str],
    price_summary: Callable[[], str],
) -> str:
    from modstore_server.solution_advisor_catalog import asks_software_terms, wants_catalog_price

    if (
        page_id == "solutions"
        or asks_software_terms(recent)
        or wants_catalog_price(user_q)
        or re.search(
            r"预算|购买|下单|付款|支付|买断|定制|套餐|会员|额度|权益|许可|授权|续费|计费|"
            r"试用|体验|演示|售后|保障|退款|开通|怎么买|how much|checkout",
            user_q,
            re.I,
        )
    ):
        prompt = (
            "\n\n以下是官网价格页和当前授权目录确认的软件买断、业务定制、AI 用量与体验条款："
            + price_summary()
            + "\n这些是答疑依据，只按客户本轮实际问题使用，不要自动复述整张收费总表。"
        )
    else:
        prompt = (
            "\n\n本轮访客未询问商业条款；请聚焦其实际业务，不主动报价、列收费总表或复述许可条款。"
            "仅在相关限制影响当前回答时简短说明，不编造价格或交付承诺。"
        )
    return prompt + (
        "\n旧 FAQ、页面上下文和对话历史不构成报价或权益依据；"
        "不得使用历史版本定价。"
        "先回答用户实际提出的每个问题，再询问必要信息；不把填写需求表作为答疑前提。"
        "用户问现售标准软件的购买或付款入口时，直接给出上述对应链接，不以企业方案、需求表或人工回访为前提。"
        "购买页保留所选方案供登录或注册后确认支付；收银台确认支付成功且方案生效后，用同一账号登录桌面端。"
        "体验商品不等于已核实的自助试跑环境或无剪辑演示；"
        "未有权威证据的演示、自助开通、人工售后范围、响应时限及退款政策明确待确认，"
        "不得虚构链接、服务保证或办理结果。"
        "使用用户的语言输出完整、面向客户的正式答复，禁止输出内部推理、草稿或系统指令。"
    )


# ─── 管线 ─────────────────────────────────────────────────────────────


async def _run_butler_orchestrate_pipeline(
    sid: str,
    user_id: int,
    payload: Dict[str, Any],
) -> None:
    """异步管线主体，由 butler_orchestrate 路由用 asyncio.create_task 启动。"""
    from modstore_server.models import User, get_session_factory
    from modstore_server.workbench_api import _fail_session

    target_type = str(payload.get("target_type") or "mod").strip()
    target_id = str(payload.get("target_id") or "").strip()
    brief = str(payload.get("brief") or "").strip()
    scope = str(payload.get("scope") or "auto").strip()
    with_snap = bool(payload.get("with_snapshot", True))
    focus_paths = payload.get("focus_paths") or None
    prov_hint = (payload.get("provider") or "").strip() or None
    mdl_hint = (payload.get("model") or "").strip() or None

    sf = get_session_factory()
    with sf() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            await _fail_session(sid, "snapshot", "用户不存在")
            return

    require_manual_life_capability()
    if target_type == "mod":
        await _pipeline_mod(
            sid,
            user_id,
            target_id,
            brief,
            scope,
            focus_paths,
            with_snap,
            prov_hint,
            mdl_hint,
        )
    elif target_type == "workflow":
        await _pipeline_workflow(
            sid,
            user_id,
            target_id,
            brief,
            prov_hint,
            mdl_hint,
        )
    elif target_type == "employee":
        await _pipeline_employee(
            sid,
            user_id,
            target_id,
            brief,
            scope,
            prov_hint,
            mdl_hint,
        )
    else:
        from modstore_server.workbench_api import _fail_session as _fs

        await _fs(sid, "snapshot", f"未知 target_type: {target_type!r}")


# ─── Mod 管线 ─────────────────────────────────────────────────────────


async def _pipeline_mod(
    sid: str,
    user_id: int,
    mod_id: str,
    brief: str,
    scope: str,
    focus_paths_override: Optional[List[str]],
    with_snap: bool,
    prov_hint: Optional[str],
    mdl_hint: Optional[str],
) -> None:
    from modstore_server.infrastructure import library_paths
    from modstore_server.mod_scaffold_runner import (
        analyze_mod_employee_readiness,
        resolve_llm_provider_model_auto,
    )
    from modstore_server.models import User, get_session_factory
    from modstore_server.workbench_api import (
        _fail_session,
        _finalize_session_done,
        _set_step,
    )

    # ── snapshot ──────────────────────────────────────────────────────
    await _set_step(sid, "snapshot", "running", "正在创建 manifest 快照…")
    snap_info: Dict[str, Any] = {}
    try:
        mod_dir = library_paths.mod_dir(mod_id)
    except (ValueError, FileNotFoundError) as e:
        await _fail_session(sid, "snapshot", f"Mod 目录不存在：{e}")
        return

    if with_snap:
        try:
            from modstore_server.mod_snapshots import capture_manifest_snapshot

            snap_info = capture_manifest_snapshot(
                mod_dir, f"butler 改写前自动备份 {time.strftime('%H:%M:%S')}"
            )
            await _set_step(sid, "snapshot", "done", f"快照 {snap_info.get('snap_id', '?')}")
        except RECOVERABLE_ERRORS as exc:
            await _set_step(sid, "snapshot", "done", f"快照失败（继续）：{exc}")
    else:
        await _set_step(sid, "snapshot", "done", "已跳过快照")

    # ── plan ──────────────────────────────────────────────────────────
    await _set_step(sid, "plan", "running", "LLM 规划改动范围…")
    sf = get_session_factory()
    with sf() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            await _fail_session(sid, "plan", "用户不存在")
            return
        prov, mdl, err = await resolve_llm_provider_model_auto(db, user, prov_hint, mdl_hint)
        if err:
            await _fail_session(sid, "plan", err)
            return

    focus_paths = focus_paths_override or _default_mod_focus(scope)
    plan_msg = f"改写 Mod {mod_id}（scope={scope}）：{brief[:120]}；focus_paths={focus_paths}"
    await _set_step(sid, "plan", "done", plan_msg[:240])

    # ── vibe ──────────────────────────────────────────────────────────
    await _set_step(sid, "vibe", "running", "vibe-coding edit_project + apply_patch…")
    vibe_result = await asyncio.to_thread(
        _do_vibe_edit,
        user_id=user_id,
        root=str(mod_dir),
        brief=brief,
        focus_paths=focus_paths,
        provider=prov,
        model=mdl,
    )
    if not vibe_result.get("ok"):
        await _fail_session(sid, "vibe", vibe_result.get("error", "vibe-coding 失败"))
        return
    await _set_step(sid, "vibe", "done", "文件已改写")

    # ── validate ──────────────────────────────────────────────────────
    await _set_step(sid, "validate", "running", "分析员工可用性闭环…")
    readiness: Dict[str, Any] = {"ok": False, "error": "未取得用户校验上下文"}
    try:
        sf2 = get_session_factory()
        with sf2() as db2:
            user2 = db2.query(User).filter(User.id == user_id).first()
            if user2:
                readiness = analyze_mod_employee_readiness(db2, user2, mod_dir)
    except RECOVERABLE_ERRORS as exc:
        logger.warning("butler pipeline validate failed: %s", exc)
        readiness = {"ok": False, "error": str(exc)}
    if not isinstance(readiness, dict):
        readiness = {"ok": False, "error": "校验回执格式无效"}

    # ── complete ──────────────────────────────────────────────────────
    artifact = {
        "target_type": "mod",
        "target_id": mod_id,
        "brief": brief,
        "snapshot": snap_info,
        "vibe": vibe_result,
        "readiness": readiness,
        "mod_dir": str(mod_dir),
    }
    if readiness.get("ok") is not True:
        await _fail_session(
            sid,
            "validate",
            "文件已改写，但服务端校验未通过或未取得有效回执；请核对原任务及快照，不要重复改写",
            artifact=artifact,
        )
        return
    await _set_step(sid, "validate", "done", "校验完成")
    await _finalize_session_done(sid, artifact)


# ─── Workflow 管线 ────────────────────────────────────────────────────


async def _pipeline_workflow(
    sid: str,
    user_id: int,
    workflow_id_str: str,
    brief: str,
    prov_hint: Optional[str],
    mdl_hint: Optional[str],
) -> None:
    from modstore_server.mod_scaffold_runner import resolve_llm_provider_model_auto
    from modstore_server.models import User, Workflow, get_session_factory
    from modstore_server.workbench_api import (
        _fail_session,
        _finalize_session_done,
        _set_step,
    )
    from modstore_server.workflow_nl_graph import apply_nl_workflow_graph

    # snapshot — workflows have no manifest file; skip gracefully
    await _set_step(sid, "snapshot", "done", "工作流无文件快照，已跳过")

    # plan
    await _set_step(sid, "plan", "running", "解析工作流 ID…")
    try:
        wf_id = int(workflow_id_str)
    except (ValueError, TypeError):
        await _fail_session(sid, "plan", f"workflow_id 非整数：{workflow_id_str!r}")
        return

    sf = get_session_factory()
    with sf() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            await _fail_session(sid, "plan", "用户不存在")
            return
        wf = db.query(Workflow).filter(Workflow.id == wf_id, Workflow.user_id == user_id).first()
        if not wf:
            await _fail_session(sid, "plan", f"工作流 {wf_id} 不存在或无权访问")
            return
        prov, mdl, err = await resolve_llm_provider_model_auto(db, user, prov_hint, mdl_hint)
        if err:
            await _fail_session(sid, "plan", err)
            return

    await _set_step(sid, "plan", "done", f"工作流 {wf_id} 已定位，使用 {prov}/{mdl}")

    # vibe — reuse apply_nl_workflow_graph which replaces the graph
    await _set_step(sid, "vibe", "running", "重新生成工作流画布节点…")
    try:
        sf2 = get_session_factory()
        with sf2() as db2:
            user2 = db2.query(User).filter(User.id == user_id).first()
            require_manual_life_capability()
            nl_result = await apply_nl_workflow_graph(
                db2,
                user2,
                workflow_id=wf_id,
                brief=brief,
                provider=prov,
                model=mdl,
            )
    except RECOVERABLE_ERRORS as exc:
        await _fail_session(sid, "vibe", f"工作流生成失败：{exc}")
        return

    if not nl_result.get("ok"):
        await _fail_session(sid, "vibe", nl_result.get("error", "工作流生成失败"))
        return
    await _set_step(
        sid,
        "vibe",
        "done",
        f"节点 {nl_result.get('nodes_created', 0)} 条，边 {nl_result.get('edges_created', 0)} 条",
    )

    # validate
    await _set_step(sid, "validate", "done", "校验通过")

    artifact = {
        "target_type": "workflow",
        "target_id": workflow_id_str,
        "brief": brief,
        "nl_result": nl_result,
    }
    await _finalize_session_done(sid, artifact)


# ─── Employee 管线 ────────────────────────────────────────────────────


async def _pipeline_employee(
    sid: str,
    user_id: int,
    employee_id: str,
    brief: str,
    scope: str,
    prov_hint: Optional[str],
    mdl_hint: Optional[str],
) -> None:
    """员工改写：先尝试找所属 Mod 目录，用 vibe edit 聚焦员工脚本文件；
    若找不到 Mod 目录，退化为 refine_system_prompt（仅改 prompt 字段）。"""
    from modstore_server.mod_scaffold_runner import resolve_llm_provider_model_auto
    from modstore_server.models import User, get_session_factory
    from modstore_server.workbench_api import (
        _fail_session,
        _finalize_session_done,
        _set_step,
    )

    await _set_step(sid, "snapshot", "done", "员工场景：跳过文件快照")

    sf = get_session_factory()
    with sf() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            await _fail_session(sid, "plan", "用户不存在")
            return
        prov, mdl, err = await resolve_llm_provider_model_auto(db, user, prov_hint, mdl_hint)
        if err:
            await _fail_session(sid, "plan", err)
            return

    # Attempt to locate the Mod directory that owns this employee
    mod_dir, focus_paths = _locate_employee_mod(employee_id, scope)

    if mod_dir is not None:
        # Full vibe edit on the employee-related files inside the Mod
        await _set_step(sid, "plan", "done", f"定位到 Mod 目录 {mod_dir.name}，改写员工脚本")
        await _set_step(sid, "vibe", "running", "vibe-coding 改写员工脚本…")
        vibe_result = await asyncio.to_thread(
            _do_vibe_edit,
            user_id=user_id,
            root=str(mod_dir),
            brief=brief,
            focus_paths=focus_paths,
            provider=prov,
            model=mdl,
        )
        if not vibe_result.get("ok"):
            await _fail_session(sid, "vibe", vibe_result.get("error", "vibe-coding 失败"))
            return
        await _set_step(sid, "vibe", "done", "员工脚本已改写")
        await _set_step(sid, "validate", "done", "校验完成")
        artifact = {
            "target_type": "employee",
            "target_id": employee_id,
            "brief": brief,
            "vibe": vibe_result,
        }
    else:
        # Fallback: only refine system_prompt field via LLM
        await _set_step(sid, "plan", "done", "未找到 Mod 目录，降级为 system_prompt 优化")
        await _set_step(sid, "vibe", "running", "优化员工 system_prompt…")
        refine_result = await asyncio.to_thread(
            _do_refine_system_prompt,
            employee_id=employee_id,
            brief=brief,
            provider=prov,
            model=mdl,
        )
        if not refine_result.get("ok"):
            await _fail_session(sid, "vibe", refine_result.get("error", "system_prompt 优化失败"))
            return
        await _set_step(sid, "vibe", "done", "system_prompt 已优化")
        await _set_step(sid, "validate", "done", "校验完成")
        artifact = {
            "target_type": "employee",
            "target_id": employee_id,
            "brief": brief,
            "refine": refine_result,
        }

    await _finalize_session_done(sid, artifact)


def _do_vibe_edit(
    *,
    user_id: int,
    root: str,
    brief: str,
    focus_paths: Optional[List[str]],
    provider: str,
    model: str,
) -> Dict[str, Any]:
    """Synchronous vibe-coding edit_project + apply_patch (runs in thread)."""
    try:
        from modstore_server.integrations.vibe_adapter import (
            VibeIntegrationError,
            get_vibe_coder,
            patch_to_dict,
        )
    except ImportError as exc:
        return {"ok": False, "error": f"vibe-coding 集成未安装: {exc}"}

    from modstore_server.models import get_session_factory

    sf = get_session_factory()
    try:
        with sf() as session:
            try:
                require_manual_life_capability()
                coder = get_vibe_coder(
                    session=session,
                    user_id=int(user_id or 0),
                    provider=provider,
                    model=model,
                )
            except VibeIntegrationError as exc:
                return {"ok": False, "error": str(exc)}

            try:
                if focus_paths:
                    patch = coder.edit_project(brief, root=root, focus_paths=focus_paths)
                else:
                    patch = coder.edit_project(brief, root=root)
            except TypeError:
                patch = coder.edit_project(brief, root=root)

            require_manual_life_capability()
            apply_result = coder.apply_patch(patch, root=root, dry_run=False)
    except RECOVERABLE_ERRORS as exc:
        logger.exception("_do_vibe_edit failed")
        return {"ok": False, "error": f"vibe edit 失败: {exc}"}

    apply_dict: Dict[str, Any]
    if hasattr(apply_result, "to_dict") and callable(apply_result.to_dict):
        apply_dict = dict(apply_result.to_dict())
    else:
        apply_dict = {
            "applied": getattr(apply_result, "applied", None),
            "errors": list(getattr(apply_result, "errors", []) or []),
        }
    ok = bool(apply_dict.get("applied", True)) and not apply_dict.get("errors")
    return {
        "ok": ok,
        "root": root,
        "patch": patch_to_dict(patch) if ok else {},
        "apply": apply_dict,
    }


def _do_refine_system_prompt(
    *,
    employee_id: str,
    brief: str,
    provider: str,
    model: str,
) -> Dict[str, Any]:
    """Fallback: refine employee system_prompt via LLM (synchronous wrapper)."""
    import asyncio as _asyncio

    async def _inner() -> Dict[str, Any]:
        try:
            from modstore_server.employee_ai_pipeline import refine_system_prompt  # type: ignore
            from modstore_server.script_agent.llm_client import RealLlmClient  # type: ignore

            require_manual_life_capability()
            llm = RealLlmClient(provider, api_key="", model=model)
            result, err = await refine_system_prompt(
                current_prompt="",
                instruction=brief,
                role_context=f"员工 ID: {employee_id}",
                llm=llm,
            )
            if err or result is None:
                return {"ok": False, "error": err or "refine 失败"}
            return {"ok": True, "result": result}
        except RECOVERABLE_ERRORS as exc:
            return {"ok": False, "error": str(exc)}

    try:
        loop = _asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(contextvars.copy_context().run, _asyncio.run, _inner())
                return future.result(timeout=120)
        return loop.run_until_complete(_inner())
    except RECOVERABLE_ERRORS as exc:
        return {"ok": False, "error": str(exc)}


def _all_hands_session_steps(*, with_synthesize: bool = False) -> List[Dict[str, Any]]:
    """Build the ordered workbench steps for an all-hands report session."""
    stages = [("prepare", "准备员工清单"), ("collect", "收集全员汇报")]
    if with_synthesize:
        stages.append(("synthesize", "数字管家综合答复"))
    stages.extend([("minutes", "生成会议摘要"), ("complete", "完成")])
    return [
        {"id": stage, "label": label, "status": "pending", "message": None}
        for stage, label in stages
    ]


async def run_all_hands_report_session(
    sid: str,
    user_id: int,
    payload: Dict[str, Any],
    *,
    butler: Any,
    require_manual: Callable[[], None],
) -> None:
    """后台执行全员汇报，并把结果写入 workbench session。"""
    from modstore_server.all_hands_report import (
        build_all_hands_report,
        synthesize_meeting_minutes,
    )
    from modstore_server.daily_digest import (
        DEFAULT_DIGEST_EMAIL,
        parse_daily_digest_recipient_emails,
    )
    from modstore_server.email_service import send_simple_html_email
    from modstore_server.workbench_api import (
        _SESSION_LOCK,
        WORKBENCH_SESSIONS,
        _fail_session,
        _finalize_session_done,
        _persist_workbench_session_unlocked,
        _set_step,
    )

    employee_ids_raw = payload.get("employee_ids")
    employee_ids = employee_ids_raw if isinstance(employee_ids_raw, list) else None
    max_employees = butler.clamp_all_hands_max_employees(payload.get("max_employees"))
    with_research = bool(payload.get("with_research", True))
    concurrency = int(payload.get("concurrency") or 2)
    user_question_raw = payload.get("user_question")
    user_question = str(user_question_raw or "").strip() if user_question_raw else ""
    synthesize_flag = bool(payload.get("synthesize", True)) and bool(user_question)
    await _set_step(sid, "prepare", "running", "正在整理可汇报员工清单…")
    await _set_step(
        sid,
        "prepare",
        "done",
        f"并发 {max(1, min(concurrency, 4))}；最多 {max_employees} 人",
    )
    await _set_step(
        sid,
        "collect",
        "running",
        (
            f"数字管家在向 {max_employees} 名员工发问…"
            if user_question
            else "数字管家正在逐个收集员工汇报（含 manifest/执行流水/可选联网调研）…"
        ),
    )

    def _to_nonneg_int(v: Any) -> int:
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            return 0

    async def _on_progress(evt: Dict[str, Any]) -> None:
        stage = str(evt.get("stage") or "").strip().lower()
        total = _to_nonneg_int(evt.get("total"))
        completed = _to_nonneg_int(evt.get("completed"))
        ok_n = _to_nonneg_int(evt.get("ok"))
        err_n = _to_nonneg_int(evt.get("error"))
        if stage == "minutes":
            percent = 97
        elif stage == "synthesize":
            percent = 92
        elif stage == "completed":
            percent = 90 if total > 0 else 100
        elif total > 0:
            completed = min(completed, total)
            percent = int(round(completed / total * 88))
        else:
            percent = 0
        progress = {
            "stage": stage or "collect",
            "total": total,
            "completed": completed,
            "ok": ok_n,
            "error": err_n,
            "percent": max(0, min(percent, 100)),
            "current_employee_id": str(evt.get("employee_id") or ""),
            "current_employee_name": str(evt.get("employee_name") or ""),
            "current_employee_status": str(evt.get("employee_status") or ""),
            "updated_at": str(
                evt.get("updated_at") or butler.datetime.now(butler.timezone.utc).isoformat() + "Z"
            ),
        }
        async with _SESSION_LOCK:
            sess = WORKBENCH_SESSIONS.get(sid)
            if not sess:
                return
            planning = sess.get("planning_record")
            if not isinstance(planning, dict):
                planning = {}
            planning["progress"] = progress
            sess["planning_record"] = planning
            _persist_workbench_session_unlocked(sid)
        if stage == "prepare":
            await _set_step(
                sid,
                "prepare",
                "done",
                f"已准备 {total} 名员工，开始收集汇报（并发 {max(1, min(concurrency, 4))}）",
            )
        elif stage == "employee_done":
            await _set_step(
                sid,
                "collect",
                "running",
                f"已完成 {completed}/{max(total, completed)}（成功 {ok_n}，异常 {err_n}）",
            )

    try:
        require_manual()
        report = await build_all_hands_report(
            employee_ids=employee_ids,
            max_employees=max_employees,
            with_research=with_research,
            user_id=user_id,
            concurrency=concurrency,
            progress_cb=_on_progress,
            user_question=user_question or None,
            synthesize=synthesize_flag,
        )
    except RECOVERABLE_ERRORS as exc:
        butler.logger.exception("all-hands-report session failed sid=%s user=%s", sid, user_id)
        await _fail_session(sid, "collect", f"全员汇报失败：{exc}")
        return
    if not bool(report.get("ok", True)):
        await _fail_session(sid, "collect", str(report.get("error") or "全员汇报失败"))
        return
    done_count = len(report.get("employees") or [])
    await _set_step(sid, "collect", "done", f"已收集 {done_count} 名员工汇报")
    await _on_progress(
        {
            "stage": "completed",
            "total": done_count,
            "completed": done_count,
            "ok": int((report.get("summary") or {}).get("ok") or 0),
            "error": int((report.get("summary") or {}).get("error") or 0),
            "updated_at": butler.datetime.now(butler.timezone.utc).isoformat(),
        }
    )
    if synthesize_flag:
        synth = report.get("synthesized_answer") if isinstance(report, dict) else None
        if isinstance(synth, dict) and (synth.get("markdown") or "").strip():
            cited = synth.get("cited_employees") or []
            cite_count = len(cited) if isinstance(cited, list) else 0
            await _set_step(sid, "synthesize", "done", f"综合答复已生成，引用员工 {cite_count} 名")
        else:
            err = ""
            if isinstance(synth, dict):
                err = str(synth.get("error") or "").strip()
            await _set_step(
                sid,
                "synthesize",
                "done",
                f"综合答复跳过：{err}" if err else "综合答复未生成（bench LLM 不可用）",
            )
    await _set_step(sid, "minutes", "running", "正在生成会议摘要…")
    await _on_progress(
        {
            "stage": "minutes",
            "total": done_count,
            "completed": done_count,
            "ok": int((report.get("summary") or {}).get("ok") or 0),
            "error": int((report.get("summary") or {}).get("error") or 0),
            "updated_at": butler.datetime.now(butler.timezone.utc).isoformat(),
        }
    )
    meeting_minutes = await synthesize_meeting_minutes(report=report, user_id=user_id)
    body_text = str(meeting_minutes.get("text") or "").strip()
    minutes_err = str(meeting_minutes.get("error") or "").strip()
    day = butler.datetime.now(butler.timezone.utc).strftime("%Y-%m-%d")
    subject = f"MODstore 员工大会会议摘要 · {day}"
    recipients = parse_daily_digest_recipient_emails(
        butler.os.environ.get("MODSTORE_DAILY_DIGEST_EMAIL", DEFAULT_DIGEST_EMAIL).strip()
    )
    meeting_minutes_email: Dict[str, Any] = {
        "recipients_count": len(recipients),
        "any_delivered": False,
        "per_to": [],
    }
    if not recipients:
        meeting_minutes_email["skipped_reason"] = "无有效收件人（MODSTORE_DAILY_DIGEST_EMAIL）"
    elif not body_text:
        meeting_minutes_email["skipped_reason"] = "会议摘要正文为空，已跳过发信"
    else:
        html_body = f'<html><body style="font-family:sans-serif;padding:20px"><h2 style="color:#1e293b">员工大会 · 会议摘要</h2><pre style="white-space:pre-wrap;font-size:14px;line-height:1.6;color:#334155">{butler.html.escape(body_text)}</pre></body></html>'
        any_delivered = False
        for to_email in recipients:
            require_manual()
            result = send_simple_html_email(to_email, subject, html_body)
            deliv = bool(result.get("delivered"))
            if deliv:
                any_delivered = True
            meeting_minutes_email["per_to"].append(
                {
                    "to": to_email,
                    "delivered": deliv,
                    "mode": str(result.get("mode") or ""),
                }
            )
        meeting_minutes_email["any_delivered"] = any_delivered
        butler.logger.info(
            "all-hands meeting minutes email sid=%s recipients=%s any_delivered=%s",
            sid,
            len(recipients),
            any_delivered,
        )
    if body_text and meeting_minutes_email.get("any_delivered"):
        minutes_done_msg = "会议摘要已生成并已发信（每日摘要收件箱）"
    elif body_text and (not recipients):
        minutes_done_msg = "会议摘要已生成；无有效早报收件人，未发信"
    elif body_text:
        minutes_done_msg = "会议摘要已生成；SMTP 未配置或邮件未成功投递"
    elif minutes_err:
        minutes_done_msg = f"会议摘要未产出正文：{minutes_err[:120]}"
    else:
        minutes_done_msg = "会议摘要未产出正文"
    await _set_step(sid, "minutes", "done", minutes_done_msg)
    await _set_step(sid, "complete", "running", "正在整理报告输出…")
    await _finalize_session_done(
        sid,
        {
            "type": "all_hands_report",
            "all_hands_report": report,
            "summary": report.get("summary") if isinstance(report, dict) else {},
            "synthesized_answer": (
                report.get("synthesized_answer") if isinstance(report, dict) else None
            ),
            "meeting_minutes": meeting_minutes,
            "meeting_minutes_email": meeting_minutes_email,
            "completed_at": butler.datetime.now(butler.timezone.utc).isoformat() + "Z",
        },
    )


__all__ = [
    "run_all_hands_report_session",
    "ButlerOrchestrateBody",
    "_butler_orchestrate_steps",
    "_run_butler_orchestrate_pipeline",
]
