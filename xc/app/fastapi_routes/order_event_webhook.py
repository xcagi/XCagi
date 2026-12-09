"""MODstore 订单事件 webhook：接收 payment.paid 并桥接进 FHD。

端点：POST /api/xcmax/webhooks/modstore/payment
投递头（见 PAYMENT_CONTRACT §4）：
  X-Modstore-Webhook-Id / Event / Timestamp / Signature: sha256=<hmac>
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.application.order_event_app_service import ingest_paid_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/xcmax/webhooks", tags=["order-bridge"])


@router.post("/modstore/payment")
async def modstore_payment_webhook(
    request: Request,
    body: dict[str, Any] = Body(...),
    x_modstore_webhook_signature: str | None = Header(
        default=None, alias="X-Modstore-Webhook-Signature"
    ),
    x_modstore_webhook_timestamp: str | None = Header(
        default=None, alias="X-Modstore-Webhook-Timestamp"
    ),
    x_modstore_webhook_id: str | None = Header(default=None, alias="X-Modstore-Webhook-Id"),
):
    raw = await request.body()
    logger.info(
        "收到 MODstore webhook 请求 id=%s event=%s",
        x_modstore_webhook_id,
        (request.headers.get("X-Modstore-Webhook-Event") or ""),
    )
    result = await run_in_threadpool(
        ingest_paid_event,
        body,
        hmac_signature=x_modstore_webhook_signature,
        raw=raw,
        timestamp=x_modstore_webhook_timestamp,
        event_id=x_modstore_webhook_id,
    )
    logger.info("MODstore webhook 处理结果 %s", result)
    if not result.get("accepted"):
        reason = result.get("reason")
        status = {"bus_unavailable": 503, "delivery_unknown": 409, "event_identity_conflict": 409}
        return JSONResponse(
            {
                "success": False,
                **{key: value for key, value in result.items() if key != "accepted"},
            },
            status_code=status.get(reason, 400),
        )
    return JSONResponse({"success": True, "data": result})
