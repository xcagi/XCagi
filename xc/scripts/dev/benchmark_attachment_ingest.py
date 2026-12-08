"""Measure the production attachment route using synthetic files and an isolated account."""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import math
import os
import resource
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from app.application.attachment_artifacts import router as routes
from app.application.attachment_artifacts.models import ArtifactScope
from app.application.attachment_artifacts.store import ArtifactStore
from app.infrastructure.auth import dependencies


def csv_input(count):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["id", "sku", "qty", "name", "warehouse", "memo"])
    for i in range(count):
        writer.writerow([i, f"SKU{i}", 1, f"商品{i}", "W1", "synthetic"])
    return stream.getvalue().encode()


def percentiles_ms(durations):
    ordered = sorted(durations)
    return {
        f"p{p}": round(1000 * ordered[math.ceil(len(ordered) * p / 100) - 1], 3)
        for p in (50, 95, 99)
    }


async def measure(row_count, concurrency, requests):
    payload = csv_input(row_count)
    digest = hashlib.sha1(payload, usedforsecurity=False).hexdigest()
    app = FastAPI()
    app.include_router(routes.router)
    parse_durations = []
    save_durations = []
    health_lags = []
    round_trips = []
    ids = {}
    active = True

    @app.get("/health")
    async def health():
        return {"ok": True}

    def timed(fn, durations):
        def invoke(*args, **kwargs):
            start = time.monotonic()
            result = fn(*args, **kwargs)
            durations.append(time.monotonic() - start)
            return result

        return invoke

    with (
        tempfile.TemporaryDirectory() as root,
        patch.dict(os.environ, XCAGI_DATA_DIR=root),
        patch.object(
            dependencies, "resolve_session_user", lambda req: SimpleNamespace(id=11, tenant_id=7)
        ),
        patch.object(routes, "parse_file", timed(routes.parse_file, parse_durations)),
        patch.object(ArtifactStore, "save", timed(ArtifactStore.save, save_durations)),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:

            async def probe():
                while active:
                    planned = time.monotonic() + 0.01
                    await asyncio.sleep(0.01)
                    reply = await client.get("/health")
                    assert reply.json() == {"ok": True}
                    health_lags.append(time.monotonic() - planned)

            async def upload(i):
                filename = f"probe-{i % concurrency}.csv"
                start = time.monotonic()
                reply = await client.post(
                    "/api/attachments/", files={"files": (filename, payload, "text/csv")}
                )
                round_trips.append(time.monotonic() - start)
                reply.raise_for_status()
                (item,) = reply.json()["results"]
                assert item["status"] == "ok" and item["name"] == filename
                ident = item["artifact"]["id"]
                assert ids.setdefault(filename, ident) == ident

            heartbeat = asyncio.create_task(probe())
            await asyncio.sleep(0)
            started = time.monotonic()
            try:
                for offset in range(0, requests, concurrency):
                    await asyncio.gather(
                        *(upload(i) for i in range(offset, min(offset + concurrency, requests)))
                    )
            finally:
                elapsed = time.monotonic() - started
                active = False
                await heartbeat
        store = ArtifactStore(root, scope=ArtifactScope("11", "7"))
        assert len(store.list_all()) == len(ids) == concurrency
        for filename, ident in ids.items():
            record = store.get(ident)
            assert record.name == filename and record.sha1 == digest
            assert record.sheets[0].row_count == row_count
            rows = store.load_rows(ident)[Path(filename).stem]
            assert (
                len(rows) == row_count and rows[0][0] == "0" and rows[-1][0] == str(row_count - 1)
            )
            del rows
    assert len(parse_durations) == len(save_durations) == len(round_trips) == requests
    return {
        "rows": row_count,
        "bytes_per_file": len(payload),
        "requests": requests,
        "concurrency": concurrency,
        "health_samples": len(health_lags),
        "parse_ms": percentiles_ms(parse_durations),
        "storage_ms": percentiles_ms(save_durations),
        "http_ms": percentiles_ms(round_trips),
        "health_lag_ms": percentiles_ms(health_lags),
        "requests_per_second": round(requests / elapsed, 3),
        "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--concurrency", required=True, type=int, choices=(1, 4, 16))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = {"source_sha": os.environ.get("GITHUB_SHA"), "samples": []}
    for count in (1000, 50000, 150000):
        result = asyncio.run(measure(count, args.concurrency, 100))
        report["samples"].append(result)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result), flush=True)
    if args.concurrency == 1 and result["health_lag_ms"]["p95"] >= 50:
        raise SystemExit("150k-row upload missed the 50ms P95 independent health target")
