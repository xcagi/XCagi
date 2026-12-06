"""宿主电子签通道状态和待接入的供应商接口。"""

from __future__ import annotations

import os
from typing import Any


def esign_channel_status() -> dict[str, Any]:
    """报告本机选择的通道；宿主尚未接入签署执行器。"""
    provider = os.getenv("ESIGN_PROVIDER", "").strip().lower() or "unconfigured"
    if provider not in {"unconfigured", "stub", "fadada"}:
        provider = "unsupported"
    return {"provider": provider, "needs_fadada": provider == "fadada", "available": False}


def esign_provider_name() -> str:
    """返回当前电子签供应商标识（如 'stub' / 'fadada'）。"""
    raise NotImplementedError("esign_adapter 尚未实现：esign_provider_name")


class EsignAdapter:
    """电子签适配器协议：解析 webhook 回调。"""

    def parse_webhook(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("esign_adapter 尚未实现：EsignAdapter.parse_webhook")


def get_esign_adapter() -> EsignAdapter:
    """返回当前通道的电子签适配器实例。"""
    raise NotImplementedError("esign_adapter 尚未实现：get_esign_adapter")
