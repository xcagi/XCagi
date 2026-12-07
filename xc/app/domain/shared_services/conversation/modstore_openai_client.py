"""OpenAI-compatible completion and streaming interface for the existing market adapter."""
from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, Dict, List

from app.application.market_llm import streaming
from app.application.market_llm.protocols import OpenAIPorts
from app.application.market_llm.responses import _to_openai_object

if TYPE_CHECKING:
    from .modstore_adapter import ModstorePlatformAdapter


class _ModstoreOpenAICompletions:
    def __init__(self, adapter: ModstorePlatformAdapter):
        self._adapter = adapter

    def create(
        self,
        *,
        messages: List[Dict[str, Any]],
        model: str | None = None,
        stream: bool = False,
        temperature: float = 0.7,
        max_tokens: int = 2000,
        **kwargs,
    ) -> Any:
        if stream:
            return self._stream(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        result = self._adapter.chat_completion_sync(
            messages=messages, temperature=temperature, max_tokens=max_tokens, model=model, **kwargs
        )
        return _to_openai_object(result)

    def _stream(
        self,
        *,
        messages: List[Dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 2000,
        **kwargs,
    ) -> Iterator[Any]:
        ports = OpenAIPorts(
            self._adapter.chat_completion_sync,
            self._adapter.stream_chat_completion_sync,
            self._adapter.model_name,
        )
        yield from streaming.stream_openai_response(
            ports,
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            extra=kwargs,
        )


class _ModstoreOpenAIChat:
    def __init__(self, adapter: ModstorePlatformAdapter):
        self.completions = _ModstoreOpenAICompletions(adapter)


class ModstoreOpenAICompatibleClient:
    """Small OpenAI SDK-compatible facade backed by the Xiuci platform LLM API."""

    is_modstore_openai_compatible = True

    def __init__(self, adapter: ModstorePlatformAdapter):
        self.adapter = adapter
        self.chat = _ModstoreOpenAIChat(adapter)

    @property
    def default_model(self) -> str:
        return self.adapter.resolve_default_route()[1]

    @property
    def default_provider(self) -> str:
        return self.adapter.resolve_default_route()[0]
