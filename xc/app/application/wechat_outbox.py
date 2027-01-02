"""Original WeChat outbox, host claims and channel evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
import uuid
from contextlib import contextmanager
from typing import Any

from filelock import FileLock


def _binding(item):
    return hashlib.sha256(json.dumps([item.get(k) for k in (
        "id", "source", "order_id", "market_user_id", "kind", "target", "text", "files", "authorization",
        "requester", "file_versions", "customer_revision"
    )]).encode()).hexdigest()


def _customer_revision(uid):
    from app.domain.shared_services.user_cs_pipeline import _pipeline_file, _read_pipeline_file

    doc = _read_pipeline_file(_pipeline_file(uid), strict=True) or {}
    intake = doc.get("intake_form") or {}
    identity = [doc.get(k) for k in ("username", "erp_customer_id", "erp_customer_name", "landing_contact_id")]
    return hashlib.sha256(json.dumps([uid, identity, intake.get("name"), intake.get("company")]).encode()).hexdigest()


def _file_versions(files):
    versions = []
    for path in files:
        st = os.stat(path, follow_symlinks=False)
        versions.append(f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}")
    return versions


def _outbound_error(target, text, authorization, files=()):
    if not target:
        return "缺少接收人/群名称"
    if not text and not files:
        return "缺少发送内容或附件"
    if len(text) > 2000:
        return "消息内容不能超过 2000 字"
    if not authorization:
        return "微信接待名单中没有唯一匹配的授权目标，已拦截"
    if re.search(r"<\s*/?\s*(?:tool_call|function|parameter)\b", text, re.I):
        return "外发文本含工具标记，已安全拦截"
    return ""


def _tool_replay(items, item):
    """Resolve a repeated request inside the same outbox transaction as append."""
    matches = [old for old in items if old.get("source") == "wechat_tool"
               and old.get("order_id") == item["order_id"]]
    if not matches:
        return None
    old = matches[0]
    if (len(matches) != 1 or not _bound(old) or not old.get("id")
            or sum(row.get("id") == old["id"] for row in items) != 1):
        return {"ok": False, "error": "原单身份待核对，未重发", "reconciliation_required": True}
    if old["binding"] != _binding(dict(item, id=old["id"])):
        return {"ok": False, "error": "原单与本次目标、授权或内容不一致，已拦截"}
    result = {"ok": True, "id": old["id"], "replayed": True}
    status = old.get("status")
    if status == "sent" and _verified(old):
        return dict(result, delivery_state="sent")
    if status == "pending" or (status == "sending" and time.time() - old.get("claimed_at", 0) <= 180):
        return dict(result, delivery_state="queued")
    return dict(result, delivery_state="unknown")


def _bound(item):
    customer = item.get("market_user_id")
    return bool(item.get("order_id") and item.get("authorization")
                and item.get("binding") == _binding(item)
                and (item.get("source") != "host_delivery"
                     or (type(customer) is int and customer > 0 and not item["files"])))


def _record_channel(item, file, sent):
    # Store the transport result now. Business effects still belong to send_once
    # in the original authorized operation and require fresh evidence verification.
    from app.domain.shared_services.user_cs_pipeline import _mutate_customer_file

    def update(doc):
        row = doc.get("outbound_receipts", {}).get(item["order_id"])
        if (not row or row.get("id") != item["id"] or row.get("binding") != item["binding"]
                or row.get("delivery_state") not in ("queued", "unknown")):
            return False
        if row.get("channel_state") == "sent":
            return False
        row["channel_state"] = "sent" if sent else "unknown"
        if not sent:
            row["delivery_state"] = "unknown"
        return True

    _mutate_customer_file(file, item["market_user_id"], update, "")


def _snapshot(item, snap):
    if (not isinstance(snap, dict) or snap.get("target") != item["target"]
            or set(snap) != {"target", "peer", "window", "rows"}):
        return False
    rows = snap.get("rows")
    return (isinstance(rows, list) and len(rows) <= 4096
            and all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x)
                    for x in [snap.get("window"), snap.get("peer"), *rows])
            and len(set(rows)) == len(rows))


def _parts(it):
    parts = ([("text", it["text"])] if it["text"] else []) + [("file", p) for p in it["files"]]
    return [{"kind": kind, "sha256": hashlib.sha256(value.encode()).hexdigest()} for kind, value in parts]


def _verified(it):
    """One authenticated dispatch, one strictly appended outgoing row per part."""
    ack = it.get("evidence")
    if not isinstance(ack, dict) or not it.get("host") or not it.get("dispatch_id"):
        return False
    if set(ack) != {"status", "ok", "message_sent", "id", "order_id", "binding", "claim_id",
                    "dispatch_id", "after", "results"}:
        return False
    if (ack.get("status") != "sent" or ack.get("ok") is not True or ack.get("message_sent") is not True
            or any(not it.get(k) or ack.get(k) != it[k] for k in
                   ("id", "order_id", "binding", "claim_id", "dispatch_id"))):
        return False
    before, after = it.get("before"), ack.get("after")
    if not _snapshot(it, before) or not _snapshot(it, after):
        return False
    if any(before[k] != after[k] for k in ("peer", "window")):
        return False
    parts = _parts(it)
    added = after["rows"][len(before["rows"]):]
    if not parts or len(added) != len(parts) or after["rows"] != before["rows"] + added:
        return False
    return ack.get("results") == [
        {"row": row, "direction": "outbound", **part} for row, part in zip(added, parts)
    ]


class WeChatOutbox:
    def __init__(self, data_dir, bridge_owner):
        self.data_dir = data_dir
        self.bridge_owner = bridge_owner

    @contextmanager
    def _outbox_lock(self):
        # Serialize the claim and receipt across backend workers, including restarts.
        path = self._active_outbox_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(path) + ".lock", timeout=5):
            yield

    def _active_outbox_path(self):
        return self.data_dir() / "wechat-active-outbox.json"

    def _load_active_outbox(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self._active_outbox_path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        items = raw.get("items") if isinstance(raw, dict) else raw
        if not isinstance(items, list) or any(not isinstance(row, dict) for row in items):
            raise ValueError("外发原单无法核对")
        return items

    def _save_active_outbox(self, items: list[dict[str, Any]]) -> None:
        p = self._active_outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def _authorized_target(self, target: str) -> str:
        """Match exactly one full entry and freeze its authorization revision."""
        if not isinstance(target, str) or not target or "…" in target or "..." in target or any(not c.isprintable() for c in target):
            return ""
        try:
            raw = (self.data_dir() / "wechat-allowlist.json").read_bytes()
            names = json.loads(raw)
        except (OSError, ValueError):
            return ""
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return ""

        def folded(name):
            return unicodedata.normalize("NFKC", name.strip()).casefold()

        if len(names) > 50 or [n for n in names if folded(n) == folded(target)] != [target]:
            return ""
        return hashlib.sha256(raw).hexdigest()

    def enqueue_wechat_active(self, target: str, text: str, files: list[str] | None = None, *,
                              source: str = "wechat_delivery", market_user_id: int | None = None,
                              order_id: str = "", requester: tuple[str, str] | None = None) -> dict[str, Any]:
        from pathlib import Path

        if requester is not None and not all(requester):
            return {"ok": False, "error": "无法核实外发所属账号和租户"}
        target = str(target or "").strip()
        text = str(text or "").strip()
        raw_files = files if isinstance(files, list) else []
        clean_files: list[str] = []
        for raw in raw_files:
            raw_path = str(raw or "").strip()
            if not raw_path:
                continue
            if len(clean_files) >= 8:
                return {"ok": False, "error": "附件最多 8 个"}
            fp = Path(raw_path).expanduser()
            if not fp.is_file():
                return {"ok": False, "error": f"附件不存在：{raw_path}"}
            if fp.stat().st_size <= 0:
                return {"ok": False, "error": f"附件是空文件：{fp.name}"}
            clean_files.append(str(fp.resolve()))
        authorization = self._authorized_target(target)
        if reason := _outbound_error(target, text, authorization, clean_files):
            return {"ok": False, "error": reason}
        item = {
            "id": f"wxactive-{uuid.uuid4().hex[:16]}",
            "kind": "chat",
            "target": target,
            "text": text,
            "files": clean_files,
            "file_versions": _file_versions(clean_files),
            "requester": list(requester) if requester else None,
            "source": str(source or ""),
            "market_user_id": market_user_id,
            "customer_revision": _customer_revision(market_user_id) if source == "host_delivery" and market_user_id else "",
            "authorization": authorization,
            "order_id": order_id or (uuid.uuid4().hex if source != "host_delivery" else ""),
            "status": "pending",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        item["binding"] = _binding(item)
        with self._outbox_lock():
            items = self._load_active_outbox()
            if source == "wechat_tool":
                if prior := _tool_replay(items, item):
                    return prior
                if any(it.get("source") == source and it.get("target") == target and it.get("text") == text
                       and it.get("files", []) == clean_files and (not _bound(it) or not _verified(it)
                       or it.get("status") != "sent") for it in items):
                    return {"ok": False, "error": "原发送已提交，请核对原回执，勿重发", "reconciliation_required": True}
            if market_user_id and any(
                it.get("source") == source and it.get("market_user_id") in (None, market_user_id)
                and it.get("target") == target and it.get("text") == text and not it.get("files")
                and (not _bound(it) or it.get("order_id") == order_id or it.get("status") != "sent")
                for it in items
            ):
                return {"ok": False, "error": "历史原单待核对，未重发"}
            # Never evict an original outstanding/unknown send to make space.
            items = [
                it for it in items
                if it.get("source") == "wechat_tool" or it.get("status") in ("pending", "sending", "uncertain")
                or time.time() - float(it.get("updated_at") or 0) < 86_400
                or (it.get("source") == "host_delivery" and
                    (not _bound(it) or not self._original_receipt(it, ("sent", "confirmed", "readback"))))
            ]
            if len(items) >= 2000:
                return {"ok": False, "error": "外发队列需要人工核对归档，未创建新原单"}
            items.append(item)
            self._save_active_outbox(items)
        return {"ok": True, "id": item["id"], "target": target, "binding": item["binding"]}

    def _original_receipt(self, item, states=("queued",)):
        if item["source"] != "host_delivery":
            if item["id"].startswith("wxactive-"):
                return True
            if item["source"] == "campus":
                return True  # campus checks its current contact inside its own atomic claim
            return self.bridge_owner(item["market_user_id"], item["source"], item["id"]) is not None
        from app.domain.shared_services.user_cs_pipeline import _pipeline_file, _read_pipeline_file

        if item.get("customer_revision") != _customer_revision(item["market_user_id"]):
            return False
        path = _pipeline_file(item["market_user_id"])
        matches = []
        for file in (path, path.parent / "notice_receipts" / path.name):
            doc = _read_pipeline_file(file, strict=True) or {}
            row = (doc.get("outbound_receipts") or {}).get(item["order_id"])
            if row is not None:
                matches.append((file, row))
        if len(matches) != 1 or not isinstance(matches[0][1], dict):
            return False
        file, receipt = matches[0]
        if receipt.get("delivery_state") == "submitting":
            return None  # publisher has not committed the queue ID yet
        return (receipt.get("id") == item["id"] and receipt.get("binding") == item["binding"]
                and receipt.get("delivery_state") in states and file)

    def claim_wechat_active(self, host: str = "", requester=None, item_id="") -> dict[str, Any] | None:
        now = time.time()
        with self._outbox_lock():
            items = self._load_active_outbox()
            dirty = False
            picked = None
            for it in items:
                if it.get("status") == "sending" and now - it.get("claimed_at", 0) > 180:
                    it.update(status="uncertain", updated_at=now)
                    dirty = True
                if not host or picked or it.get("status") != "pending":
                    continue
                if (item_id and it.get("id") != item_id) or (it.get("requester") and it["requester"] != requester):
                    continue
                original = _bound(it) and self._original_receipt(it)
                if original is None:
                    continue
                if (not original or it["authorization"] != self._authorized_target(it["target"])
                        or sum(row.get("id") == it["id"] for row in items) != 1):
                    it.update(status="uncertain", updated_at=now)
                else:
                    it.update(status="sending", claimed_at=now, updated_at=now,
                              claim_id=uuid.uuid4().hex, host=host)
                    picked = {k: v for k, v in it.items() if k != "host"}
                dirty = True
            if dirty:
                self._save_active_outbox(items)
            return picked

    def ack_wechat_active(self, host: str, body: dict[str, Any]) -> dict[str, Any]:
        item_id = body.get("id")
        rejected = {"ok": False, "id": item_id, "status": "unverified"}
        with self._outbox_lock():
            items = self._load_active_outbox()
            matches = [row for row in items if row.get("id") == item_id]
            if len(matches) != 1 or not host:
                return rejected
            it = matches[0]
            if (it.get("status") not in ("sending", "uncertain") or not _bound(it)
                    or it.get("host") != host or any(not it.get(k) or body.get(k) != it[k]
                        for k in ("claim_id", "binding", "order_id"))):
                return rejected
            now = time.time()
            if it["kind"] == "moment":
                success = body.get("ok") is True and not body.get("error")
                it.update(status="sent" if success else "failed", updated_at=now)
                self._save_active_outbox(items)
                return {"ok": True, "id": item_id, "status": "moment", "source": it["source"],
                        "message_sent": success}
            if body.get("status") == "prepare":
                snap = body.get("before")
                try:
                    intact = _file_versions(it["files"]) == it["file_versions"]
                except (OSError, TypeError, KeyError):
                    intact = False
                if (not intact or body.get("parts") != _parts(it) or not body.get("parts")
                        or set(body) != {"id", "order_id", "binding", "claim_id", "status", "before", "parts"}
                        or it.get("dispatch_id") or it["status"] != "sending" or now - it["claimed_at"] > 180
                        or it["authorization"] != self._authorized_target(it["target"]) or not _snapshot(it, snap)
                        or not self._original_receipt(it)):
                    return rejected
                if any(old is not it and old.get("target") == it["target"]
                       and old.get("authorization") == it["authorization"] and old.get("before")
                       and old["before"].get("peer") != snap["peer"] for old in items):
                    return rejected
                it.update(before=snap, dispatch_id=uuid.uuid4().hex)
                self._save_active_outbox(items)
                return {"ok": True, "id": item_id, "status": "prepared", "dispatch_id": it["dispatch_id"]}
            if it.get("dispatch_id") != body.get("dispatch_id"):
                return rejected
            original = self._original_receipt(it, ("queued", "unknown"))
            valid = bool(original) and _verified({**it, "evidence": body})
            if valid:
                # A previous transcript row cannot settle another order in the same conversation.
                rows = {result["row"] for result in body["results"]}
                valid = not any(old.get("before", {}).get("peer") == it["before"]["peer"]
                                and any(part.get("row") in rows for part in old.get("evidence", {}).get("results", []))
                                for old in items if old is not it)
            if valid:
                it["evidence"] = body
            it.update(status="sent" if valid else "uncertain", updated_at=now)
            self._save_active_outbox(items)
        if it["source"] == "host_delivery" and original:
            _record_channel(it, original, valid)
        return {"ok": True, "id": item_id, "status": it["status"], "message_sent": valid,
                "recipient_received": False, "recipient_confirmed": False, "source": it["source"]}

    def _bridge_claim(self, host, uid, origin, item):
        """A recovered employee job must not drive the desktop twice."""
        identifier = str(item.get("id") or "")
        target = item.get("target") or ""
        if not identifier or identifier.startswith("wxactive-"):
            return None
        moment = item.get("kind") == "moment" and origin == "campus"
        revision = "moment" if moment else self._authorized_target(target)
        if not revision or (not moment and (item.get("kind", "chat") != "chat" or
                                           item.get("attempts", 1) != 1 or item.get("status", "sending") != "sending")):
            return None
        with self._outbox_lock():
            items = self._load_active_outbox()
            if len(items) >= 2000 or any(it.get("id") == identifier for it in items):
                return None
            row = dict(id=identifier, order_id=identifier, source=origin, market_user_id=uid,
                       target=target, text=item.get("text") or "", files=item.get("files") or [],
                       authorization=revision, kind="moment" if moment else "chat", status="sending",
                       claim_id=uuid.uuid4().hex, host=host, claimed_at=time.time(), updated_at=time.time())
            row["file_versions"] = _file_versions(row["files"])
            row["binding"] = _binding(row)
            items.append(row)
            self._save_active_outbox(items)
            return {**item, **{k: v for k, v in row.items() if k != "host"}}
