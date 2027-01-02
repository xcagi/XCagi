"""Offline UI adapter. Never starts a desktop or connects to a device."""

import asyncio
import hashlib

from app.application import wechat_reception as queue

HOST = "synthetic-host"
CONTEXT = {"user_id": 1, "_outbox_host": HOST}


def ack(body, context=CONTEXT):
    return asyncio.run(queue.campus_outbox_ack(context, body))


def prepare(item):
    identity = {k: item[k] for k in ("id", "binding", "claim_id", "order_id")}
    before = {"peer": "a" * 64, "window": "b" * 64, "target": item["target"], "rows": ["c" * 64]}
    parts = ([("text", item["text"])] if item["text"] else []) + [("file", f) for f in item["files"]]
    results = [
        dict(row=f"{i:064x}", kind=k, direction="outbound", sha256=hashlib.sha256(v.encode()).hexdigest())
        for i, (k, v) in enumerate(parts)
    ]
    expected = [dict(kind=r["kind"], sha256=r["sha256"]) for r in results]
    response = ack(dict(identity, status="prepare", before=before, parts=expected))
    assert response["status"] == "prepared"
    return dict(
        identity,
        dispatch_id=response["dispatch_id"],
        status="sent",
        ok=True,
        message_sent=True,
        after=dict(before, rows=before["rows"] + [r["row"] for r in results]),
        results=results,
    )


def claim():
    item = queue.claim_wechat_active(HOST)
    if item:
        item["report"] = prepare(item)
    return item


def report(item, **fields):
    return ack({**item["report"], **fields})
