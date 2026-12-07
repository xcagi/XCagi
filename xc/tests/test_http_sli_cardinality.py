"""Regression for bounded HTTP SLI labels (issue #968)."""

import asyncio

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.parser import text_string_to_metric_families
from starlette.staticfiles import StaticFiles

from app.fastapi_app.middleware_extra import register_http_sli_middleware
from app.utils import metrics


def test_http_sli_uses_bounded_route_templates(monkeypatch, tmp_path):
    registry = CollectorRegistry()
    counter = Counter(
        "api_requests_total", "HTTP requests", ["method", "endpoint", "status"],
        registry=registry,
    )
    histogram = Histogram(
        "api_request_duration_seconds", "HTTP duration", ["method", "endpoint"],
        registry=registry,
    )
    monkeypatch.setattr(metrics, "api_requests_total", counter)
    monkeypatch.setattr(metrics, "api_request_duration_seconds", histogram)
    monkeypatch.setattr(metrics, "record_business_http_request", lambda *args: None)
    app = FastAPI()
    register_http_sli_middleware(app)

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.post("/api/auth/login")
    async def login():
        return {"ok": True}

    @app.get("/customers/{customer_id}")
    async def customer(customer_id: str):
        if customer_id == "missing":
            raise HTTPException(404)
        return {"id": customer_id}

    @app.get("/api/long-endpoint-name")
    async def long_name():
        return {}

    app.mount("/assets", StaticFiles(directory=tmp_path), name="assets")

    async def request_all():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for index in range(3000):
                assert (await client.get(f"/x{index:04x}")).status_code == 404
            for index in range(12):
                assert (await client.request(f"CUSTOM{index}", f"/z{index:04x}")).status_code == 404
            for index in range(5):
                assert (await client.get(f"/assets/file{index}")).status_code == 404
            assert (await client.get("/api/health")).status_code == 200
            assert (await client.post("/api/auth/login")).status_code == 200
            assert (await client.get("/customers/alice")).status_code == 200
            assert (await client.get("/customers/bob")).status_code == 200
            assert (await client.get("/customers/missing")).status_code == 404
            assert (await client.post("/customers/alice")).status_code == 405
            assert (await client.get("/api/long-endpoint-name")).status_code == 200
            assert (await client.get("/metrics")).status_code == 404

    asyncio.run(request_all())
    samples = [
        sample
        for family in text_string_to_metric_families(generate_latest(registry).decode())
        for sample in family.samples
    ]
    counts = {
        (sample.labels["method"], sample.labels["endpoint"], sample.labels["status"]): sample.value
        for sample in samples
        if sample.name == "api_requests_total"
    }
    assert counts == {
        ("GET", "__unmatched__", "404"): 3000,
        ("OTHER", "__unmatched__", "404"): 12,
        ("GET", "/assets/{path}", "404"): 5,
        ("GET", "/api/health", "200"): 1,
        ("POST", "/api/auth/login", "200"): 1,
        ("GET", "/customers/{customer_id}", "200"): 2,
        ("GET", "/customers/{customer_id}", "404"): 1,
        ("POST", "/customers/{customer_id}", "405"): 1,
        ("GET", "/api/long-endpoint-name", "200"): 1,
    }
    observations = [
        sample.value for sample in samples if sample.name == "api_request_duration_seconds_count"
    ]
    assert len(observations) == 8
    assert sum(observations) == sum(counts.values()) == 3024
