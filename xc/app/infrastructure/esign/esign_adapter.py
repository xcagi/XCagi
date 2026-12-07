"""宿主电子签通道状态和法大大已登记任务的回调适配。"""

from __future__ import annotations

import os
import re
from typing import Any


def esign_channel_status() -> dict[str, Any]:
    """报告本机选择的通道；宿主尚未接入创建签署任务的执行器。"""
    provider = os.getenv("ESIGN_PROVIDER", "").strip().lower() or "unconfigured"
    if provider not in {"unconfigured", "stub", "fadada"}:
        provider = "unsupported"
    return {"provider": provider, "needs_fadada": provider == "fadada", "available": False}


def esign_provider_name() -> str:
    provider = esign_channel_status()["provider"]
    if provider not in {"stub", "fadada"}:
        raise NotImplementedError("电子签通道未配置")
    return provider


class EsignAdapter:
    def parse_webhook(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Only a verified whole-task completion can confirm the host registration."""
        biz = payload.get("biz")
        if (
            payload.get("_fadada_callback") is not True
            or payload.get("event") != "sign-task-finished"
            or not isinstance(biz, dict)
            or biz.get("signTaskStatus") not in ("sign_completed", "task_finished")
        ):
            raise ValueError("未确认原签署任务完成")

        task_id = biz.get("signTaskId")
        reference = biz.get("transReferenceId")
        # XCAGI uses the canonical customer number as its FASC passthrough reference.
        # This only locates the pipeline; the locked domain write checks its registration.
        if not isinstance(reference, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", reference):
            raise ValueError("缺少原合同参考编号")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("缺少原签署任务")
        return {
            "signed": True,
            "market_user_id": int(reference),
            "task_id": task_id,
            "provider_app_id": payload.get("app_id"),
            "trans_reference_id": reference,
        }


def get_esign_adapter() -> EsignAdapter:
    if esign_provider_name() != "fadada":
        raise NotImplementedError("通道未配置法大大回调适配器")
    return EsignAdapter()
