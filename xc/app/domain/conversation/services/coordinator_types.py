"""Compatibility exports and historical result shapes for conversation consumers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain.conversation.services.context.context_models import (
    ProcessingAction as ProcessingAction,
)
from app.domain.conversation.services.context.intent_context import PendingIntent as PendingIntent


@dataclass
class IntentResult:
    """意图识别结果（向后兼容）"""

    primary_intent: str | None
    tool_key: str | None
    slots: dict[str, Any]
    is_greeting: bool = False
    is_goodbye: bool = False
    is_help: bool = False
    is_confirmation: bool = False
    is_negation_intent: bool = False
    is_negated: bool = False
    confidence: float = 0.0
    source: str = "unknown"
    intent_hints: list[str] = field(default_factory=list)


@dataclass
class ProcessingResult:
    """处理结果（向后兼容）"""

    action: ProcessingAction
    text: str
    data: dict[str, Any]
    pending_intent: PendingIntent | None = None
