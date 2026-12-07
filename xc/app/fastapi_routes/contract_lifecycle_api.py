"""合同生命周期 + 电子签 webhook。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.fastapi_routes.xcmax_admin_auth import (
    require_admin_account_session as _require_admin_session,
)
from app.schemas.contract_lifecycle_schemas import (
    ContractTransitionBody,
    EsignSignCompleteBody,
    EsignStartBody,
)

router = APIRouter(prefix="/api/contract-lifecycle", tags=["contract-lifecycle"])


@router.get("/esign-channel")
def esign_channel(request: Request):
    """财务统计 / 电子签页：展示当前 ESIGN_PROVIDER 与是否需法大大。"""
    gate = _require_admin_session(request)
    if gate is not None:
        return gate
    from app.infrastructure.esign.esign_adapter import esign_channel_status

    return JSONResponse(esign_channel_status())


@router.get("/status")
def contract_lifecycle_status(market_user_id: int, username: str = ""):
    from app.application.business_route_facade import contract_block, load_customer_pipeline

    uid = int(market_user_id)
    doc = load_customer_pipeline(uid, username=username)
    block = contract_block(doc)
    task = block.get("esign_task") if isinstance(block.get("esign_task"), dict) else {}
    fields = doc.get("contract_fields") if isinstance(doc.get("contract_fields"), dict) else {}
    if not isinstance(task, dict):
        task = {}
    sign_url = str(task.get("sign_url") or "").strip()
    if not isinstance(fields, dict):
        fields = {}
    return JSONResponse(
        {
            "success": True,
            "data": {
                "market_user_id": uid,
                "stage": doc.get("stage"),
                "username": doc.get("username"),
                "erp_customer_name": doc.get("erp_customer_name"),
                "contract_lifecycle": block,
                "sign_url": sign_url,
                "party_a_default": str(
                    fields.get("party_a_name") or doc.get("erp_customer_name") or ""
                ).strip(),
            },
        }
    )


@router.post("/transition")
def contract_transition(body: ContractTransitionBody):
    from app.application.business_route_facade import (
        load_customer_pipeline,
        save_customer_pipeline,
        sync_contract_crm_metadata,
        transition_customer_contract,
    )

    uid = body.market_user_id
    status = body.status.strip()
    doc = load_customer_pipeline(uid, username=body.username)
    doc = transition_customer_contract(doc, status, source="api", note=body.note)
    doc = sync_contract_crm_metadata(doc)
    doc = save_customer_pipeline(doc)
    return JSONResponse({"success": True, "data": {"pipeline": doc}})


def _esign_unavailable() -> JSONResponse:
    return JSONResponse(
        {"success": False, "error": "电子签执行器尚未接入", "code": "ESIGN_UNAVAILABLE"},
        status_code=503,
    )


@router.post("/esign/start", responses={503: {"description": "电子签执行器不可用"}})
def esign_start(body: EsignStartBody):
    from app.application.business_route_facade import (
        load_customer_pipeline,
        save_customer_pipeline,
        start_customer_esign,
        sync_contract_crm_metadata,
    )
    from app.infrastructure.esign.esign_adapter import esign_channel_status

    if esign_channel_status().get("available") is not True:
        return _esign_unavailable()

    uid = body.market_user_id
    doc = load_customer_pipeline(uid, username=body.username)
    payment = doc.get("payment") if isinstance(doc.get("payment"), dict) else {}
    if not isinstance(payment, dict):
        payment = {}
    amount = payment.get("contract_amount_cents")
    try:
        doc = start_customer_esign(
            doc,
            party_a=body.party_a,
            party_b=body.party_b or str(doc.get("erp_customer_name") or ""),
            amount_cents=int(amount) if amount is not None else None,
        )
    except NotImplementedError:
        return _esign_unavailable()
    doc = sync_contract_crm_metadata(doc)
    doc = save_customer_pipeline(doc)
    return JSONResponse({"success": True, "data": {"pipeline": doc}})


def _read_public_signing_task(task_id: str, token: str, *, agreed: bool = True):
    from app.infrastructure.esign.esign_adapter import esign_provider_name
    from app.infrastructure.esign.stub_esign_store import (
        get_task,
        task_ttl_exceeded,
        verify_sign_token,
    )

    try:
        if esign_provider_name() != "stub":
            return JSONResponse(
                {"success": False, "error": "当前通道非自建电子签"}, status_code=400
            )
        if not agreed:
            return JSONResponse({"success": False, "error": "请先勾选同意条款"}, status_code=400)
        if verify_sign_token(task_id, token) is not True:
            return JSONResponse({"success": False, "error": "链接无效或已过期"}, status_code=403)
        task = get_task(task_id)
        if not task:
            return JSONResponse({"success": False, "error": "签署任务不存在"}, status_code=404)
        if task_ttl_exceeded(task):
            return JSONResponse({"success": False, "error": "签署链接已过期"}, status_code=410)
    except NotImplementedError:
        return _esign_unavailable()
    return task


@router.get("/esign/sign/{task_id}", responses={503: {"description": "电子签执行器不可用"}})
def esign_sign_task_public(task_id: str, token: str = ""):
    """客户签署页拉取任务信息（无需登录，须 token）。"""
    task = _read_public_signing_task(task_id, token)
    if isinstance(task, JSONResponse):
        return task
    return JSONResponse(
        {
            "success": True,
            "data": {
                "task_id": task.get("task_id"),
                "subject": task.get("subject"),
                "party_a": task.get("party_a"),
                "party_b": task.get("party_b"),
                "amount_cents": task.get("amount_cents"),
                "status": task.get("status"),
                "signed_at": task.get("signed_at"),
                "signer_name": task.get("signer_name"),
            },
        }
    )


@router.post(
    "/esign/sign/{task_id}/complete", responses={503: {"description": "电子签执行器不可用"}}
)
def esign_sign_complete_public(task_id: str, body: EsignSignCompleteBody):
    """客户在自建签署页确认签署，自动推进合同状态。"""
    from app.application.contract_lifecycle_app_service import handle_esign_webhook
    from app.infrastructure.esign.stub_esign_store import (
        complete_task,
        get_task,
        task_ttl_exceeded,
        verify_sign_token,
    )

    task = _read_public_signing_task(task_id, body.token, agreed=body.agree)
    if isinstance(task, JSONResponse):
        return task
    if str(task.get("task_id") or "") != task_id or task.get("status") not in ("pending", "signed"):
        return JSONResponse({"success": False, "error": "原签署任务不匹配"}, status_code=409)
    owner = task.get("market_user_id")
    already_signed = task.get("status") == "signed"
    signer = (body.signer_name or task.get("party_b") or "").strip()
    if not already_signed and not signer:
        return JSONResponse({"success": False, "error": "请填写签署人姓名"}, status_code=400)

    def confirm_local_task() -> None:
        current = get_task(task_id)
        if (
            not current
            or current.get("task_id") != task_id
            or current.get("market_user_id") != owner
            or current.get("status") not in ("pending", "signed")
            or task_ttl_exceeded(current)
            or verify_sign_token(task_id, body.token) is not True
        ):
            raise ValueError("原签署任务已失效")
        if current["status"] != "signed":
            complete_task(task_id, signer_name=signer)
            stored = get_task(task_id)
            if (
                not stored
                or stored.get("status") != "signed"
                or stored.get("task_id") != task_id
                or stored.get("market_user_id") != owner
            ):
                raise ValueError("签署任务未确认完成")

    try:
        result = handle_esign_webhook(
            {"signed": True, "market_user_id": owner, "task_id": task_id},
            provider="stub",
            complete_local_task=confirm_local_task,
        )
    except NotImplementedError:
        return _esign_unavailable()
    if not result.get("success"):
        return JSONResponse(result, status_code=400)
    if already_signed:
        return JSONResponse({"success": True, "data": {"already_signed": True}})
    return JSONResponse({"success": True, "data": {"signed": True, "signer_name": signer}})


@router.post("/esign/webhook", responses={503: {"description": "电子签通道不可用"}})
async def esign_webhook(request: Request):
    """处理可通过已配置提供方核验的签署通知。"""
    fasc_app_id = (request.headers.get("X-FASC-App-Id") or "").strip()
    content_type = (request.headers.get("content-type") or "").lower()
    if fasc_app_id or "application/x-www-form-urlencoded" in content_type:
        return await _fadada_esign_webhook(request)
    return JSONResponse({"success": False, "error": "无法核验签署通知"}, status_code=403)


async def _fadada_esign_webhook(request: Request) -> PlainTextResponse | JSONResponse:
    from app.application.contract_lifecycle_app_service import handle_esign_webhook
    from app.infrastructure.esign.esign_adapter import get_esign_adapter
    from app.infrastructure.esign.fadada_fasc_client import (
        parse_fadada_callback_biz,
        verify_fadada_callback_signature,
    )

    form = await request.form()
    values = form.getlist("bizContent")
    if len(values) > 1 or (values and not isinstance(values[0], str)):
        return JSONResponse({"success": False, "error": "签署通知字段不唯一"}, status_code=400)
    biz_content = values[0] if values else ""
    headers = {}
    for key, value in request.headers.items():
        key = key.lower()
        if key.startswith("x-fasc-") and key in headers:
            return JSONResponse({"success": False, "error": "签署通知字段不唯一"}, status_code=400)
        headers[key] = value
    try:
        verified = verify_fadada_callback_signature(headers, biz_content)
    except NotImplementedError:
        return JSONResponse({"success": False, "error": "签署通知核验服务不可用"}, status_code=503)
    if verified is not True:
        return JSONResponse({"success": False, "error": "无法核验签署通知"}, status_code=403)

    try:
        biz = parse_fadada_callback_biz(biz_content)
        event = headers.get("x-fasc-event", "")
        adapter = get_esign_adapter()
        parsed = adapter.parse_webhook(
            {
                "_fadada_callback": True,
                "app_id": headers.get("x-fasc-app-id"),
                "event": event,
                "biz": biz,
            }
        )
    except NotImplementedError:
        return _esign_unavailable()
    except ValueError:
        return JSONResponse({"success": False, "error": "签署通知格式无效"}, status_code=400)
    if not isinstance(parsed, dict):
        return JSONResponse({"success": False, "error": "签署通知格式无效"}, status_code=400)
    result = handle_esign_webhook(parsed, provider="fadada")
    if not result.get("success"):
        return JSONResponse(result, status_code=400)
    return PlainTextResponse('{"msg":"success"}', media_type="application/json")
