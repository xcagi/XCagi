"""053: exercise burst delivery and downstream backpressure on the pinned SDK.

This verifies the host's demand-driven boundary, not a maximum size for the
SDK's internal notification queue. The protocol process is deterministic and
does not contact a model or execute a business operation.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from app.infrastructure.xiaox import XiaoxTransport
from tests.test_infrastructure.test_xiaox_transport_contract import (
    config as config,
    fake_runtime as fake_runtime,
)

_BURST_SIZE = 2048
_PAYLOAD_SIZE = 256


@pytest.mark.parametrize("cancel_consumer", [False, True], ids=["drain", "cancel"])
def test_event_pump_burst_with_paused_consumer(config, fake_runtime, monkeypatch, cancel_consumer):
    binary, log = fake_runtime
    anchor = '        if mode == "disconnect":'
    source = binary.read_text(encoding="utf-8")
    assert source.count(anchor) == 1
    # Extend the existing protocol fixture, keeping its real SDK startup,
    # routing, thread identity and subprocess ownership unchanged.
    burst = rf'''        if mode == "event-pump-burst":
            notify("item/started", {{"threadId":"thread-1","turnId":"turn-1",
              "item":{{"type":"agentMessage","id":"message-1","text":"","phase":"final_answer"}}}})
            parts = []
            for number in range({_BURST_SIZE}):
                delta = f"{{number:06d}}:" + "x" * {_PAYLOAD_SIZE}
                parts.append(delta)
                notify("item/agentMessage/delta", {{"threadId":"thread-1","turnId":"turn-1",
                  "itemId":"message-1","delta":delta}})
                if number == 15:
                    with log.open("a") as out:
                        out.write(json.dumps({{"event_pump_burst": True}}) + "\n")
            notify("item/completed", {{"threadId":"thread-1","turnId":"turn-1",
              "item":{{"type":"agentMessage","id":"message-1","text":"".join(parts),
                "phase":"final_answer"}}}})
            finish()
            continue
'''
    binary.write_text(source.replace(anchor, burst + anchor, 1), encoding="utf-8")

    async def scenario():
        settings = replace(config, codex_bin=str(binary), turn_timeout_seconds=30)
        async with XiaoxTransport(settings) as runtime:
            await runtime.start_thread()
            client = runtime._client
            process = client._proc
            original_call = runtime._call
            pulls = 0

            async def observe_call(fn, *args, **kwargs):
                nonlocal pulls
                if fn.__name__ == "next_turn_notification":
                    pulls += 1
                return await original_call(fn, *args, **kwargs)

            monkeypatch.setattr(runtime, "_call", observe_call)
            stream = runtime.stream_turn("event-pump-burst")
            ready = asyncio.Event()
            release = asyncio.Event()
            events = []

            async def consume():
                try:
                    events.append(await anext(stream))
                    assert events[0]["method"] == "turn/started"
                    ready.set()
                    await release.wait()
                    async for event in stream:
                        events.append(event)
                        if len(events) % 32 == 0:
                            # Simulate downstream scheduling delay without
                            # starting a second reader or buffering in the host.
                            await asyncio.sleep(0.001)
                finally:
                    await stream.aclose()

            consumer = asyncio.create_task(consume())
            try:
                async with asyncio.timeout(20):
                    await ready.wait()
                    # The source must actually have emitted a burst while
                    # the host was paused; sleeping alone is not evidence.
                    while '"event_pump_burst": true' not in log.read_text(encoding="utf-8"):
                        await asyncio.sleep(0.01)
                    assert pulls == 0
                    assert len(events) == 1
                    if cancel_consumer:
                        consumer.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await consumer
                    else:
                        release.set()
                        await consumer
            finally:
                if not consumer.done():
                    consumer.cancel()
                    await asyncio.gather(consumer, return_exceptions=True)

            assert runtime._streaming is False
            assert runtime.turn_id == ""
            if cancel_consumer:
                assert runtime._client is None
                assert process.poll() is not None
                assert len(events) == 1
            else:
                assert [event["method"] for event in events] == [
                    "turn/started",
                    "item/started",
                    *(["item/agentMessage/delta"] * _BURST_SIZE),
                    "item/completed",
                    "turn/completed",
                ]
                expected = [
                    f"{number:06d}:" + "x" * _PAYLOAD_SIZE for number in range(_BURST_SIZE)
                ]
                assert [event["payload"]["delta"] for event in events[2:-2]] == expected
                assert events[-2]["payload"]["item"]["text"] == "".join(expected)
                assert events[-1]["payload"]["turn"]["status"] == "completed"
                assert all(event["thread_id"] == "thread-1" for event in events)
                assert all(event["turn_id"] == "turn-1" for event in events)
                assert not events[-1]["terminal_readback_pending"]
                assert runtime._client is client
        assert process.poll() is not None

    asyncio.run(scenario())
    requests = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert sum(row.get("method") == "turn/start" for row in requests) == 1
    assert not any(row.get("method") == "thread/read" for row in requests)
