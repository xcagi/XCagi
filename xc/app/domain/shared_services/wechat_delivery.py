"""Delivery receipts for the customer-service WeChat sender port."""

from __future__ import annotations

from typing import Any


class _UnavailableWeChatSender:
    """Default host transport when no outbound WeChat backend is installed."""

    def send_wechat_message(self, contact: str, text: str) -> dict[str, Any]:
        return {
            "success": False,
            "message_sent": False,
            "error": "desktop automation backend not installed in this build",
        }


def get_wechat_sender() -> _UnavailableWeChatSender:
    return _UnavailableWeChatSender()


def message_was_sent(receipt: object) -> bool:
    return (
        isinstance(receipt, dict)
        and receipt.get("success") is True
        and receipt.get("message_sent") is True
    )
