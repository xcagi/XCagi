"""Connection lifetime and request isolation for marketplace catalog reads."""

import asyncio
import json
from contextlib import suppress
from unittest.mock import AsyncMock, call
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException

from app.infrastructure.mods import catalog_client as catalog

pytestmark = pytest.mark.asyncio


async def test_ten_pages_use_one_connection_and_close_it(monkeypatch):
    connections = []
    requests = []
    closed = asyncio.Event()
    total = 2000

    async def serve(reader, writer):
        connections.append(writer)
        try:
            while line := await reader.readline():
                target = line.decode("ascii").split()[1]
                query = parse_qs(urlsplit(target).query)
                start = int(query["offset"][0])
                limit = int(query["limit"][0])
                headers = {}
                while header := (await reader.readline()).strip():
                    name, value = header.decode("ascii").split(":", 1)
                    headers[name.lower()] = value.strip()
                requests.append((start, headers.get("authorization"), headers.get("cookie")))
                items = [{"pkg_id": str(i)} for i in range(start, min(total, start + limit))]
                body = json.dumps({"items": items, "total": total}).encode()
                reply = (
                    "HTTP/1.1 200 OK\r\nSet-Cookie: catalog=test; Path=/\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                )
                monkeypatch.setenv("XCAGI_CATALOG_TOKEN", f"token-{start + limit}")
                writer.write(reply.encode("ascii") + body)
                await writer.drain()
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            closed.set()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("XCAGI_MARKET_CATALOG_URL", f"http://127.0.0.1:{port}/catalog")
        monkeypatch.setenv("XCAGI_CATALOG_TOKEN", "token-0")
        rows = await catalog._fetch_market_catalog_rows()
        await asyncio.wait_for(closed.wait(), timeout=5)

    assert [row["pkg_id"] for row in rows] == [str(i) for i in range(total)]
    assert requests == [(i, f"Bearer token-{i}", None) for i in range(0, total, 200)]
    assert len(connections) == 1


@pytest.fixture
def capture_clients(monkeypatch):
    clients = []
    original_client = httpx.AsyncClient

    def install(handler):
        def make_client(**kwargs):
            client = original_client(transport=httpx.MockTransport(handler), **kwargs)
            clients.append(client)
            return client

        monkeypatch.setattr(catalog.httpx, "AsyncClient", make_client)
        return clients

    return install


async def test_page_retries_refresh_auth_clear_cookies_and_back_off(monkeypatch, capture_clients):
    requests = []
    sleep = AsyncMock()
    monkeypatch.setattr(catalog.asyncio, "sleep", sleep)
    monkeypatch.setenv("XCAGI_CATALOG_TOKEN", "token-1")

    def respond(request):
        requests.append((request.headers.get("authorization"), request.headers.get("cookie")))
        if len(requests) == 1:
            monkeypatch.setenv("XCAGI_CATALOG_TOKEN", "token-2")
            return httpx.Response(503, headers={"set-cookie": "stale=1; Path=/"})
        if len(requests) == 2:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, json={"items": [], "total": 0})

    clients = capture_clients(respond)
    assert await catalog._fetch_market_catalog_rows() == []
    assert requests == [("Bearer token-1", None)] + [("Bearer token-2", None)] * 2
    assert sleep.await_args_list == [call(0.8), call(1.6)]
    assert len(clients) == 1 and clients[0].is_closed


async def test_concurrent_account_requests_use_only_their_own_headers(capture_clients):
    requests = []
    both_started = asyncio.Event()

    async def respond(request):
        requests.append((request.url.path, request.headers["authorization"]))
        if len(requests) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=5)
        return httpx.Response(200, json={"ok": True})

    clients = capture_clients(respond)
    await asyncio.gather(
        catalog.catalog_get_json("/api/one", headers={"Authorization": "Bearer first"}),
        catalog.catalog_get_json("/api/two", headers={"Authorization": "Bearer second"}),
    )
    assert sorted(requests) == [("/api/one", "Bearer first"), ("/api/two", "Bearer second")]
    assert len(clients) == 2 and all(client.is_closed for client in clients)


async def test_cancel_during_page_closes_catalog_client(capture_clients):
    started = asyncio.Event()

    async def blocked(request):
        started.set()
        await asyncio.Event().wait()

    clients = capture_clients(blocked)
    task = asyncio.create_task(catalog._fetch_market_catalog_rows())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("status, data", [(403, {}), (200, {"items": {}})])
async def test_failed_catalog_read_closes_client_without_retry(capture_clients, status, data):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, json=data)

    clients = capture_clients(respond)
    with pytest.raises(HTTPException) as exc:
        await catalog._fetch_market_catalog_rows()
    assert exc.value.status_code == 502
    assert len(requests) == 1
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("total", [0, 2000, 2200, 2201, 2400, 4000])
async def test_market_catalog_returns_all_rows(monkeypatch, capture_clients, total):
    requests = []
    monkeypatch.setenv("XCAGI_CATALOG_USE_MARKET", "1")
    monkeypatch.setenv("XCAGI_MARKET_CATALOG_URL", "https://market.example/catalog")

    def respond(request):
        start = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        requests.append(start)
        items = [
            {"pkg_id": f"public-probe-{i}", "version": "2.0.0"}
            for i in range(start, min(total, start + limit))
        ]
        return httpx.Response(200, json={"items": items, "total": total})

    clients = capture_clients(respond)
    rows = [row async for row in catalog.iter_catalog_packages()]
    assert [row["pkg_id"] for row in rows] == [f"public-probe-{i}" for i in range(total)]
    assert requests == (list(range(0, total, 200)) or [0])
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("mode", ["budget", "empty", "drift", "invalid-total", "short-pages", "http"])
async def test_market_catalog_incomplete_never_falls_back(monkeypatch, capture_clients, mode):
    requests = []
    monkeypatch.setenv("XCAGI_CATALOG_USE_MARKET", "1")
    monkeypatch.setenv("XCAGI_MARKET_CATALOG_URL", "https://market.example/catalog")
    fallback = AsyncMock(return_value={"packages": [{"id": "stale"}]})
    monkeypatch.setattr(catalog, "catalog_get_json", fallback)

    def respond(request):
        requests.append(request)
        offset = int(request.url.params["offset"])
        total = 4001 if mode == "budget" else 401
        if mode == "http" and offset:
            return httpx.Response(403)
        if mode == "drift" and offset:
            total += 1
        if mode == "invalid-total":
            total = None
        size = 1 if mode == "short-pages" else 200
        items = [
            {"pkg_id": f"public-probe-{i}"} for i in range(offset, offset + size)
        ]
        if mode == "empty" and offset:
            items = []
        return httpx.Response(200, json={"items": items, "total": total})

    clients = capture_clients(respond)
    with pytest.raises(HTTPException) as exc:
        async for _ in catalog.iter_catalog_packages():
            pytest.fail("incomplete public catalog must not yield partial rows")
    assert exc.value.status_code == 502
    expected_calls = 20 if mode == "short-pages" else (
        1 if mode in {"budget", "invalid-total"} else 2
    )
    assert len(requests) == expected_calls
    fallback.assert_not_awaited()
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize(
    "mode",
    [
        "duplicate-page",
        "duplicate-package",
        "duplicate-version",
        "duplicate-id",
        "duplicate-trimmed",
        "missing",
        "blank",
        "numeric-package",
        "non-object",
    ],
)
async def test_market_catalog_invalid_identity_never_yields_partial_rows(
    monkeypatch, capture_clients, mode
):
    monkeypatch.setenv("XCAGI_CATALOG_USE_MARKET", "1")
    monkeypatch.setenv("XCAGI_MARKET_CATALOG_URL", "https://market.example/catalog")
    fallback = AsyncMock(return_value={"packages": [{"id": "stale"}]})
    monkeypatch.setattr(catalog, "catalog_get_json", fallback)
    requests = []

    def respond(request):
        start = int(request.url.params["offset"])
        requests.append(start)
        items = [
            {"pkg_id": f"public-probe-{i}", "id": i + 1, "version": "2.0.0"}
            for i in range(start, start + 200)
        ]
        if start:
            if mode == "duplicate-page":
                items = [
                    {"pkg_id": f"public-probe-{i}", "id": i + 1, "version": "2.0.0"}
                    for i in range(200)
                ]
            elif mode == "duplicate-package":
                items[-1]["pkg_id"] = "public-probe-0"
            elif mode == "duplicate-version":
                items[-1].update(pkg_id="public-probe-0", version="3.0.0")
            elif mode == "duplicate-id":
                items[-1]["id"] = 1
            elif mode == "duplicate-trimmed":
                items[-1]["pkg_id"] = " public-probe-0 "
            elif mode == "missing":
                del items[-1]["pkg_id"]
            elif mode == "blank":
                items[-1]["pkg_id"] = " "
            elif mode == "numeric-package":
                items[-1]["pkg_id"] = 42
            elif mode == "non-object":
                items[-1] = "broken"
        return httpx.Response(200, json={"items": items, "total": 400})

    clients = capture_clients(respond)
    with pytest.raises(HTTPException) as exc:
        async for _ in catalog.iter_catalog_packages():
            pytest.fail("incomplete public catalog must not yield partial rows")
    assert exc.value.status_code == 502
    assert requests == [0, 200]
    fallback.assert_not_awaited()
    assert len(clients) == 1 and clients[0].is_closed
