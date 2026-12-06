"""Tenant-scoped event storage and optional channel delivery.

SQLite supplies durable transactions; the existing process lock serializes
channel attempts. A stored row is not an in-app notification receipt. Failed
channels can retry; interrupted attempts stay uncertain until reconciled.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from app.utils.operational_errors import BOUNDARY_ERRORS
from app.utils.process_lock import exclusive_file_lock

__all__ = [
    "ProactiveEvent",
    "ProactiveService",
    "apprise_sender",
    "in_app_sender",
    "proactive_root",
]

logger = logging.getLogger(__name__)
DEDUPE_WINDOW_SECONDS = 24 * 60 * 60
Sender = Callable[["ProactiveEvent"], bool | None]


@dataclass(frozen=True)
class ProactiveEvent:
    kind: str
    title: str
    detail: str = ""
    fingerprint: str = ""
    user_ids: tuple[int, ...] = ()
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "kind": self.kind,
            "title": self.title,
            "detail": self.detail,
            "user_ids": list(self.user_ids),
            "created_at": self.created_at,
        }


def proactive_root() -> Path:
    base = os.environ.get("MODSTORE_RUNTIME_DIR") or tempfile.gettempdir()
    return Path(base) / "proactive"


def in_app_sender(event: ProactiveEvent) -> bool:
    """Report an actual socket send to online recipients in this process only."""
    if not event.user_ids:
        return False
    from app.infrastructure.im.ws_hub import im_ws_hub
    from app.utils.async_runtime import run_coroutine_sync

    return bool(
        run_coroutine_sync(
            im_ws_hub.broadcast_members(
                list(event.user_ids), {"type": "proactive", **event.as_dict()}
            )
        )
    )


def apprise_sender(urls: list[str] | None = None) -> Sender:
    """Deliver only to explicitly configured Apprise targets; False means skipped."""

    def send(event: ProactiveEvent) -> bool:
        configured = urls
        if configured is None:
            raw = str(os.environ.get("PROACTIVE_APPRISE_URLS") or "")
            configured = [item.strip() for item in raw.split(",") if item.strip()]
        if not configured:
            return False
        from apprise import Apprise

        client = Apprise()
        for url in configured:
            if not client.add(url):
                raise ValueError("Apprise 渠道配置无效")
        if not client.notify(body=event.detail or event.title, title=event.title):
            raise RuntimeError("Apprise 投递失败")
        return True

    return send


class ProactiveService:
    def __init__(
        self,
        root: Path | None = None,
        *,
        tenant_id: str,
        senders: list[Sender] | None = None,
        clock: Callable[[], float] = time.time,
        channel_ids: list[str] | None = None,
    ) -> None:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("主动提醒需要明确租户")
        self._root = (root or proactive_root()) / hashlib.sha256(
            tenant_id.strip().encode()
        ).hexdigest()
        self._senders = list(senders) if senders is not None else []
        self._clock = clock
        # Channel identity is independent of sender order. Ambiguous names must
        # be explicitly configured as distinct IDs, never silently share receipts.
        self._channels = list(channel_ids) if channel_ids is not None else [
            ("in_app_sender" if sender is in_app_sender else
             str(getattr(sender, "proactive_channel_id", None) or getattr(sender, "__name__", "channel")))
            for sender in self._senders
        ]
        if (
            len(self._channels) != len(self._senders)
            or any(not isinstance(name, str) or not name.strip() or ":" in name for name in self._channels)
            or len(set(self._channels)) != len(self._channels)
            or any(sender is in_app_sender and name != "in_app_sender"
                   for name, sender in zip(self._channels, self._senders, strict=True))
        ):
            raise ValueError("主动提醒渠道需要唯一、稳定的 channel_ids；站内发送使用 in_app_sender")

    def publish(self, event: ProactiveEvent) -> dict[str, Any]:
        """Persist once per recipient scope, then retry only unfinished channels."""
        if any(type(user_id) is not int or user_id < 1 for user_id in event.user_ids):
            raise ValueError("接收人必须为有效账号编号")
        fingerprint = event.fingerprint or json.dumps([event.kind, event.title, event.detail])
        key = hashlib.sha256(
            json.dumps([sorted(set(event.user_ids)), fingerprint]).encode()
        ).hexdigest()
        self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with exclusive_file_lock(
            self._root / ".publish.lock", blocking=True, timeout=30, reject_symlink=True
        ):
            with closing(sqlite3.connect(self._root / "outbox.sqlite3")) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, fingerprint TEXT, at REAL, payload TEXT)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS deliveries (event_id TEXT, channel TEXT, status TEXT, PRIMARY KEY(event_id, channel))"
                )
                row = db.execute(
                    "SELECT fingerprint, payload FROM events WHERE id=?", (event.event_id,)
                ).fetchone()
                if row:
                    saved = json.loads(row[1])
                    incoming = event.as_dict()
                    if row[0] != key or any(
                        saved[field] != incoming[field] for field in ("kind", "title", "detail")
                    ):
                        raise ValueError("原通知事件编号已绑定其他内容或接收人")
                else:
                    row = db.execute(
                        "SELECT fingerprint, payload FROM events WHERE fingerprint=? AND at>? ORDER BY at DESC LIMIT 1",
                        (key, self._clock() - DEDUPE_WINDOW_SECONDS),
                    ).fetchone()
                deduped = row is not None
                if row:
                    event = ProactiveEvent(**json.loads(row[1]), fingerprint=fingerprint)
                else:
                    db.execute(
                        "INSERT INTO events VALUES (?, ?, ?, ?)",
                        (
                            event.event_id,
                            key,
                            self._clock(),
                            json.dumps(event.as_dict(), ensure_ascii=False),
                        ),
                    )
                    # Record the intended recipients before any channel can run.
                    # The socket host can then resume even if this producer exits.
                    if in_app_sender in self._senders:
                        db.executemany(
                            "INSERT INTO deliveries (event_id, channel, status) VALUES (?, ?, 'pending')",
                            (
                                (event.event_id, f"v2:in_app_sender:{user_id}")
                                for user_id in dict.fromkeys(event.user_ids)
                            ),
                        )
                    db.commit()
                delivered: list[str] = []
                skipped: list[str] = []
                errors: list[str] = []
                for name, sender in zip(self._channels, self._senders, strict=True):
                    channel = f"v2:{name}"
                    previous = self._delivery_status(db, event.event_id, channel)
                    if sender is in_app_sender and event.user_ids and previous in {None, "skipped"}:
                        # A historical skipped aggregate proves zero successful
                        # socket sends. Delivered/failed/unknown aggregates stay fenced.
                        states = [
                            self._deliver_channel(
                                db,
                                ProactiveEvent(
                                    kind=event.kind,
                                    title=event.title,
                                    detail=event.detail,
                                    fingerprint=event.fingerprint,
                                    user_ids=(user_id,),
                                    event_id=event.event_id,
                                    created_at=event.created_at,
                                ),
                                sender,
                                f"{channel}:{user_id}",
                                errors,
                            )
                            for user_id in dict.fromkeys(event.user_ids)
                        ]
                        if all(state == "delivered" for state in states):
                            delivered.append(name)
                        elif any(state == "skipped" for state in states):
                            skipped.append(name)
                        continue
                    status = self._deliver_channel(db, event, sender, channel, errors)
                    if status == "delivered":
                        delivered.append(name)
                    elif status == "skipped":
                        skipped.append(name)
                return {
                    "ok": not errors,
                    "stored": True,
                    "deduped": deduped,
                    "fingerprint": fingerprint,
                    "event_id": event.event_id,
                    "delivered": delivered,
                    "skipped": skipped,
                    "errors": errors,
                }

    @staticmethod
    def _delivery_status(
        db: sqlite3.Connection, event_id: str, channel: str
    ) -> str | None:
        if channel == "v2:in_app_sender":
            # Historical whole-group receipts can coexist under several aliases.
            # A failed attempt might already have reached one of the recipients.
            hashed = "v2:" + hashlib.sha256(b"in_app_sender").hexdigest()
            statuses = set()
            for alias, status in db.execute(
                "SELECT channel, status FROM deliveries WHERE event_id=?", (event_id,)
            ):
                index, _, name = str(alias).partition(":")
                if alias in (channel, hashed) or (index.isdigit() and name == "in_app_sender"):
                    statuses.add(status)
            if statuses - {"delivered", "skipped"}:
                return "inflight"
            if "delivered" in statuses:
                return "delivered"
            return "skipped" if statuses else None
        row = db.execute(
            "SELECT status FROM deliveries WHERE event_id=? AND channel=?",
            (event_id, channel),
        ).fetchone()
        if row:
            return str(row[0])
        # Read old index-based receipts by their logical identity, not the
        # position of today's sender list. Unknown delivery always fences replay.
        suffix = channel.removeprefix("v2:")
        name, separator, recipient = suffix.partition(":")
        hashed = "v2:" + hashlib.sha256(name.encode()).hexdigest() + separator + recipient
        older = db.execute(
            "SELECT status FROM deliveries WHERE event_id=? AND channel=?", (event_id, hashed)
        ).fetchone()
        if older:
            return str(older[0])
        legacy = {
            str(status)
            for key, status in db.execute(
                "SELECT channel, status FROM deliveries WHERE event_id=?", (event_id,)
            )
            if str(key).partition(":")[0].isdigit()
            and str(key).partition(":")[2] == suffix
        }
        for state in ("inflight", "delivered", "failed", "skipped"):
            if state in legacy:
                return state
        return None

    def _deliver_channel(
        self,
        db: sqlite3.Connection,
        event: ProactiveEvent,
        sender: Sender,
        channel: str,
        errors: list[str],
    ) -> str:
        name = getattr(sender, "__name__", "channel")
        previous = self._delivery_status(db, event.event_id, channel)
        if previous == "delivered":
            return previous
        if previous == "inflight":
            errors.append(f"{name}: 上次投递结果未知，需核对后重试")
            return previous
        self._record_delivery(db, event.event_id, channel, "inflight")
        try:
            status = "skipped" if sender(event) is False else "delivered"
        except BOUNDARY_ERRORS as exc:
            logger.warning("Proactive channel delivery failed", exc_info=True)
            status = "failed"
            errors.append(f"{name}: {type(exc).__name__}")
        self._record_delivery(db, event.event_id, channel, status)
        return status

    @staticmethod
    def _record_delivery(db: sqlite3.Connection, event_id: str, channel: str, status: str) -> None:
        db.execute(
            "INSERT OR REPLACE INTO deliveries VALUES (?, ?, ?)", (event_id, channel, status)
        )
        db.commit()

    def claim_in_app(self, user_id: int) -> dict[str, Any] | None:
        """Claim one previously queued notification in the authenticated WS host.

        Producer processes use the same outbox and lock. Only recipient-specific
        pending/skipped/failed receipts are eligible; old ambiguous receipts
        remain fenced. A crashed claimant leaves an inflight receipt.
        """
        if type(user_id) is not int or user_id <= 0:
            return None
        path = self._root / "outbox.sqlite3"
        if not path.is_file():
            return None
        channel = f"v2:in_app_sender:{user_id}"
        with exclusive_file_lock(
            self._root / ".publish.lock", blocking=True, timeout=5, reject_symlink=True
        ):
            with closing(sqlite3.connect(path)) as db:
                hashed = "v2:" + hashlib.sha256(b"in_app_sender").hexdigest()
                rows = db.execute(
                    "SELECT id, payload FROM events WHERE EXISTS "
                    "(SELECT 1 FROM json_each(events.payload, '$.user_ids') WHERE value=?) "
                    "AND EXISTS (SELECT 1 FROM deliveries d WHERE d.event_id=events.id "
                    "AND (d.channel IN (?, ?, ?) OR d.channel LIKE ? OR d.channel LIKE ?) "
                    "AND d.status IN ('pending','skipped','failed')) ORDER BY at, rowid",
                    (user_id, channel, hashed, f"{hashed}:{user_id}", f"%:in_app_sender:{user_id}", "%:in_app_sender"),
                )
                for event_id, raw in rows:
                    aggregate = self._delivery_status(db, event_id, "v2:in_app_sender")
                    state = self._delivery_status(db, event_id, channel)
                    if aggregate not in {None, "skipped"}:
                        continue
                    if state not in {"pending", "skipped", "failed"} and not (
                        aggregate == "skipped" and state is None
                    ):
                        continue
                    self._record_delivery(db, event_id, channel, "inflight")
                    payload = json.loads(raw)
                    payload["user_ids"] = [user_id]
                    return {"type": "proactive", **payload}
        return None

    def finish_in_app(self, event_id: str, user_id: int, *, delivered: bool) -> None:
        """Only the original claim can be finalized; ambiguous socket I/O stays inflight."""
        if not delivered:
            return
        path = self._root / "outbox.sqlite3"
        channel = f"v2:in_app_sender:{user_id}"
        with exclusive_file_lock(
            self._root / ".publish.lock", blocking=True, timeout=5, reject_symlink=True
        ):
            with closing(sqlite3.connect(path)) as db:
                if self._delivery_status(db, event_id, channel) == "inflight":
                    self._record_delivery(db, event_id, channel, "delivered")

    def recent(self, limit: int = 20, *, user_id: int | None = None) -> list[dict[str, Any]]:
        """Read bounded records in this tenant; targeted rows require their recipient."""
        path = self._root / "outbox.sqlite3"
        if not path.exists():
            return []
        limit = min(100, max(1, int(limit)))
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute(
                "SELECT payload FROM events WHERE json_array_length(json_extract(payload, '$.user_ids')) = 0 OR EXISTS (SELECT 1 FROM json_each(events.payload, '$.user_ids') WHERE value=?) ORDER BY at DESC, rowid DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]
