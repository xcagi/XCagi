"""Read a single accepted model response within its event deadline."""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager

import anyio
import httpx
from httpx_sse import ServerSentEvent


class ModelStreamInterrupted(ConnectionError):
    code = "model_stream_interrupted"

    def __init__(self, reason: str) -> None:
        super().__init__("Upstream stream ended before a verified terminal response")
        self.reason = reason


@contextmanager
def model_body_read() -> Iterator[None]:
    """These errors follow accepted headers, even when no response bytes arrived."""
    try:
        yield
    except httpx.ReadTimeout as exc:
        raise ModelStreamInterrupted("read_timeout") from exc
    except (httpx.ReadError, httpx.RemoteProtocolError) as exc:
        raise ModelStreamInterrupted("read_error") from exc


async def next_model_event(
    source: AsyncGenerator[ServerSentEvent, None], deadline: float
) -> ServerSentEvent:
    remaining = deadline - time.monotonic()
    if remaining > 0:
        with anyio.move_on_after(remaining):
            with model_body_read():
                event = await anext(source, None)
            if event is None:
                raise ModelStreamInterrupted("eof")
            if event.data == "[DONE]":
                raise ModelStreamInterrupted("premature_done")
            return event
    raise ModelStreamInterrupted("event_timeout")
