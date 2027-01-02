"""内部客服商机 pipeline 档案（桌面 SQLite 栈 · JSON 侧存储）。"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from filelock import FileLock

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


class PipelineCrmGateError(Exception):
    """阶段推进被 CRM 门禁拦截。"""


PIPELINE_STAGES: list[dict[str, str]] = [
    {"id": "idle", "label": "未接触"},
    {"id": "connected", "label": "已建联"},
    {"id": "intake", "label": "需求采集"},
    {"id": "intake_done", "label": "已提交"},
    {"id": "quoted", "label": "已报价"},
    {"id": "negotiating", "label": "议价"},
    {"id": "contract_pending", "label": "待签"},
    {"id": "signed", "label": "已签"},
    {"id": "delivering", "label": "交付中"},
    {"id": "delivered", "label": "已交付"},
    {"id": "reconciled", "label": "已核销"},
]

_STAGE_ORDER = [s["id"] for s in PIPELINE_STAGES]
_STAGE_LABELS = {s["id"]: s["label"] for s in PIPELINE_STAGES}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _stage_rank(stage: str | None) -> int:
    st = str(stage or "idle")
    try:
        return _STAGE_ORDER.index(st)
    except ValueError:
        return 0


def _resolve_data_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = str(path.resolve())
        if key in seen:
            return
        seen.add(key)
        roots.append(path)

    for env_key in ("XCAGI_DATA_DIR", "XCAGI_DESKTOP_DATA_DIR"):
        raw = (os.environ.get(env_key) or "").strip()
        if raw:
            base = Path(raw).expanduser().resolve()
            add(base / "data" / "user_cs_pipelines")
            add(base / "user_cs_pipelines")

    try:
        from app.desktop_runtime.desktop_runtime_paths import get_desktop_data_dir

        base = get_desktop_data_dir()
        add(base / "data" / "user_cs_pipelines")
        add(base / "user_cs_pipelines")
    except RECOVERABLE_ERRORS:
        pass

    if not roots:
        add(Path.cwd() / "data" / "user_cs_pipelines")
    return roots


def _pipeline_roots() -> list[Path]:
    roots = _resolve_data_roots()
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
    return roots


def _pipeline_file(market_user_id: int) -> Path:
    uid = int(market_user_id)
    if uid <= 0:
        raise ValueError("market_user_id 无效")
    primary = _pipeline_roots()[0]
    return primary / f"{uid}.json"


def _default_pipeline(market_user_id: int, username: str = "") -> dict[str, Any]:
    return {
        "market_user_id": int(market_user_id),
        "username": str(username or "").strip(),
        "stage": "idle",
        "timeline": [],
        "intake_sent": False,
        "intake_form_notice_sent": False,
        "connected_welcome_sent": False,
        "last_message_preview": "",
        "intake_submitted_at": "",
        "landing_contact_id": 0,
        "intake_form": None,
        "erp_customer_id": 0,
        "erp_customer_name": "",
        "crm_opportunity_id": 0,
        "crm_quote_id": 0,
        "crm_funnel_synced_at": "",
        "crm_db_synced_at": "",
        "crm_invoice_id": 0,
        "reconciliation": None,
        "updated_at": _now_iso(),
    }


class PipelineStorageError(OSError):
    """An existing customer record could not be read safely."""


def _pipeline_identity_matches(record: dict[str, Any], path: Path) -> bool:
    if "market_user_id" not in record or not path.stem.isdecimal():
        return True
    owner = record["market_user_id"]
    if isinstance(owner, bool) or isinstance(owner, float) and not owner.is_integer():
        return False
    try:
        return int(owner) == int(path.stem)
    except (TypeError, ValueError, OverflowError):
        return False


def _read_pipeline_file(path: Path, *, strict: bool = False) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and _pipeline_identity_matches(raw, path):
            return raw
    except FileNotFoundError:
        if not path.is_symlink():
            return None
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    if strict:
        raise PipelineStorageError("客户漏斗原始档案无法读取")
    logger.warning("invalid pipeline json: %s", path)
    return None


_LEGACY_TEMP = re.compile(r"([0-9]+\.json)\.[a-f0-9]{32}\.tmp")


@lru_cache(maxsize=8)
def _legacy_temporary_paths(directory: Path) -> dict[str, list[Path]]:
    """Find old UUID staging files once per root; current writers use one fixed slot."""
    result: dict[str, list[Path]] = {}
    with os.scandir(directory) as entries:
        for entry in entries:
            match = _LEGACY_TEMP.fullmatch(entry.name)
            if match:
                result.setdefault(match[1], []).append(Path(entry.path))
    return result


def _prepare_temporary_file(path: Path, original_mode: int | None) -> Path:
    temporary = path.with_name(f"{path.name}.pending.tmp")
    if original_mode is None:
        # A missing primary can leave the only recoverable record behind, even
        # if an old writer created it since this process indexed the directory.
        with os.scandir(path.parent) as entries:
            legacy = [
                Path(entry.path)
                for entry in entries
                if entry.name.startswith(path.name + ".") and _LEGACY_TEMP.fullmatch(entry.name)
            ]
    else:
        legacy = _legacy_temporary_paths(path.parent).get(path.name, [])
    abandoned = []
    for candidate in [temporary, *legacy]:
        try:
            mode = candidate.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISREG(mode):
            abandoned.append(candidate)
        elif candidate == temporary:
            raise PipelineStorageError("客户漏斗暂存位置不是普通文件")
    if abandoned:
        if original_mode is None or _read_pipeline_file(path, strict=True) is None:
            raise PipelineStorageError("客户漏斗缺少已发布原档，请先核查保留的暂存文件")
        for candidate in abandoned:
            candidate.unlink(missing_ok=True)
    return temporary


def _write_pipeline_file(path: Path, doc: dict[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = dict(doc)
    doc["updated_at"] = _now_iso()
    payload = json.dumps(doc, ensure_ascii=False, indent=2)
    try:
        original_mode = stat.S_IMODE(path.stat().st_mode) & 0o777
    except FileNotFoundError:
        original_mode = None
    temporary = _prepare_temporary_file(path, original_mode)
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o666 if original_mode is None else original_mode,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            if original_mode is not None and os.name == "posix":
                os.fchmod(stream.fileno(), original_mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return doc


def load_pipeline(market_user_id: int, username: str = "") -> dict[str, Any]:
    uid = int(market_user_id)
    path = _pipeline_file(uid)
    doc = _read_pipeline_file(path, strict=True)
    if doc is None:
        # A writer may have installed a real record since the first read.
        with FileLock(str(path) + ".lock"):
            doc = _read_pipeline_file(path, strict=True)
            if doc is None:
                return _write_pipeline_file(path, _default_pipeline(uid, username=username))
    return _prepare_pipeline(doc, uid, username)


def _prepare_pipeline(doc: dict[str, Any], uid: int, username: str) -> dict[str, Any]:
    doc.setdefault("market_user_id", uid)
    if username and not doc.get("username"):
        doc["username"] = str(username).strip()
    doc.setdefault("stage", "idle")
    doc.setdefault("timeline", [])
    return doc


def save_pipeline(doc: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    _ = kwargs  # strict_crm 等历史参数兼容
    uid = int(doc.get("market_user_id") or 0)
    if uid <= 0:
        raise ValueError("pipeline 缺少 market_user_id")
    path = _pipeline_file(uid)
    if not _pipeline_identity_matches(doc, path):
        raise ValueError("pipeline market_user_id 无效")
    with FileLock(str(path) + ".lock"):
        _read_pipeline_file(path, strict=True)
        return _write_pipeline_file(path, doc)


def mutate_pipeline(
    market_user_id: int,
    change: Callable[[dict[str, Any]], bool],
    *,
    username: str = "",
) -> tuple[dict[str, Any], bool]:
    """Read, apply a local change, and publish under the same customer lock."""
    uid = int(market_user_id)
    if uid <= 0:
        raise ValueError("pipeline 缺少 market_user_id")
    return _mutate_customer_file(_pipeline_file(uid), uid, change, username)


class NoticeReceipts:
    """Keep unresolved notices out of the customer profile until actual submission."""
    @staticmethod
    def mutate_pipeline(uid: int, change: Callable[[dict[str, Any]], bool], *, username: str = ""):
        path = _pipeline_file(uid)
        root = path.parent / "notice_receipts"
        root.mkdir(exist_ok=True)
        return _mutate_customer_file(root / path.name, uid, change, "")


def _mutate_customer_file(path: Path, uid: int, change: Callable[[dict[str, Any]], bool],
                          username: str) -> tuple[dict[str, Any], bool]:
    with FileLock(str(path) + ".lock"):
        existing = _read_pipeline_file(path, strict=True)
        if existing is None:
            doc = _default_pipeline(uid, username=username)
        else:
            doc = _prepare_pipeline(existing, uid, username)
        changed = change(doc)
        if changed or existing is None:
            doc = _write_pipeline_file(path, doc)
        return doc, changed


def _append_timeline(doc: dict[str, Any], stage: str, source: str, note: str = "") -> None:
    entry = {"stage": stage, "at": _now_iso(), "source": source}
    if note.strip():
        entry["note"] = note.strip()
    tl = list(doc.get("timeline") or [])
    tl.append(entry)
    doc["timeline"] = tl[-30:]


def apply_pipeline_stage(doc: dict[str, Any], stage: str, source: str, note: str) -> bool:
    if stage not in _STAGE_ORDER:
        raise ValueError(f"未知阶段: {stage}")
    if doc.get("stage") == stage:
        return False
    doc["stage"] = stage
    _append_timeline(doc, stage, source, note=note)
    return True


def update_pipeline_progress(
    market_user_id: int,
    *,
    stage: str | None = None,
    intake_sent: bool = False,
    username: str = "",
    source: str = "manual",
    note: str = "",
) -> dict[str, Any]:
    normalized = stage.strip() if stage is not None else None
    if normalized is not None and normalized not in _STAGE_ORDER:
        raise ValueError(f"未知阶段: {normalized}")

    def change(doc: dict[str, Any]) -> bool:
        if normalized is not None:
            apply_pipeline_stage(doc, normalized, source, note)
        if intake_sent:
            doc["intake_sent"] = True
        return normalized is not None or intake_sent

    saved, _ = mutate_pipeline(market_user_id, change, username=username)
    return saved


def set_pipeline_stage(
    market_user_id: int,
    stage: str,
    *,
    username: str = "",
    source: str = "manual",
    note: str = "",
) -> dict[str, Any]:
    saved = update_pipeline_progress(
        market_user_id, stage=str(stage or ""), username=username, source=source, note=note
    )
    logger.info("pipeline 阶段已保存 uid=%s stage=%s source=%s", market_user_id, saved["stage"], source)
    return saved


def _display_name_from_doc(doc: dict[str, Any], username: str = "") -> str:
    intake = doc.get("intake_form")
    if isinstance(intake, dict):
        company = str(intake.get("company") or "").strip()
        if company:
            return company
        name = str(intake.get("name") or "").strip()
        if name:
            return name
    erp = str(doc.get("erp_customer_name") or "").strip()
    if erp:
        return erp
    login = str(doc.get("username") or username or "").strip()
    return login


def _iter_pipeline_docs(*, market_user_ids: set[int] | None = None) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    seen: set[int] = set()
    for root in _pipeline_roots():
        if market_user_ids is None:
            paths = sorted(root.glob("*.json")) if root.is_dir() else []
        else:
            try:
                paths = sorted(path for path in root.iterdir() if path.suffix == ".json")
            except FileNotFoundError:
                continue
        for path in paths:
            if market_user_ids is not None:
                if not path.stem.isdecimal() or int(path.stem) not in market_user_ids:
                    continue
                if int(path.stem) in seen:
                    continue
                doc = _read_pipeline_file(path, strict=True)
                if doc is None:
                    raise PipelineStorageError("客户漏斗财务来源在读取时消失")
            else:
                doc = _read_pipeline_file(path)
            if not doc:
                continue
            uid = int(doc.get("market_user_id") or 0)
            if uid <= 0:
                try:
                    uid = int(path.stem)
                except ValueError:
                    continue
                doc["market_user_id"] = uid
            if uid in seen:
                continue
            seen.add(uid)
            docs.append(doc)
    return docs


def list_pipeline_client_summaries() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for doc in _iter_pipeline_docs():
        uid = int(doc.get("market_user_id") or 0)
        if uid <= 0:
            continue
        stage = str(doc.get("stage") or "idle")
        rows.append(
            {
                "market_user_id": uid,
                "username": str(doc.get("username") or ""),
                "stage": stage,
                "stage_label": _STAGE_LABELS.get(stage, stage),
                "display_name": _display_name_from_doc(doc),
                "intake_sent": bool(doc.get("intake_sent")),
                "last_message_preview": str(doc.get("last_message_preview") or "")[:500],
                "updated_at": str(doc.get("updated_at") or ""),
            }
        )
    rows.sort(key=lambda r: (r.get("username") or "", r["market_user_id"]))
    return rows


def build_pipeline_funnel_summary(*, max_clients_per_stage: int = 8) -> dict[str, Any]:
    counts = {s["id"]: 0 for s in PIPELINE_STAGES}
    clients_by_stage: dict[str, list[dict[str, Any]]] = {s["id"]: [] for s in PIPELINE_STAGES}
    for row in list_pipeline_client_summaries():
        st = str(row.get("stage") or "idle")
        if st not in counts:
            st = "idle"
        counts[st] += 1
        bucket = clients_by_stage[st]
        if len(bucket) < max(1, int(max_clients_per_stage)):
            bucket.append(row)
    stages = [
        {
            "id": s["id"],
            "label": s["label"],
            "count": counts.get(s["id"], 0),
            "clients": clients_by_stage.get(s["id"], []),
        }
        for s in PIPELINE_STAGES
    ]
    return {
        "stages": stages,
        "total_clients": sum(counts.values()),
        "counts": counts,
    }


def auto_advance_pipeline_if_ready(
    market_user_id: int,
    *,
    username: str = "",
) -> tuple[dict[str, Any], bool]:
    def advance(doc: dict[str, Any]) -> bool:
        rank = _stage_rank(doc.get("stage"))
        for field, stage, note in (
            ("intake_submitted_at", "intake_done", "表单已提交"),
            ("intake_sent", "intake", "已发送采集话术"),
            ("connected_welcome_sent", "connected", "建联欢迎语已发送"),
        ):
            if doc.get(field) and rank < _stage_rank(stage):
                return apply_pipeline_stage(doc, stage, "auto", note)
        return False

    return mutate_pipeline(market_user_id, advance, username=username)


def analyze_customer_pipeline(
    market_user_id: int,
    *,
    username: str = "",
    message_texts: list[str] | None = None,
    has_binding: bool = False,
    intake_sent: bool = False,
) -> dict[str, Any]:
    texts = [str(t or "").strip() for t in (message_texts or []) if str(t or "").strip()]

    def change(doc: dict[str, Any]) -> bool:
        if texts:
            doc["last_message_preview"] = texts[0][:500]
        if intake_sent:
            doc["intake_sent"] = True
        if has_binding and _stage_rank(doc.get("stage")) <= _stage_rank("idle"):
            apply_pipeline_stage(doc, "connected", "analyze", "检测到群绑定")
        elif intake_sent and _stage_rank(doc.get("stage")) < _stage_rank("intake"):
            apply_pipeline_stage(doc, "intake", "analyze", "已标记采集")
        return True

    saved, _ = mutate_pipeline(market_user_id, change, username=username)
    return saved


def repair_pipeline_crm(market_user_id: int, *, username: str = "") -> dict[str, Any]:
    def mark_synced(doc: dict[str, Any]) -> bool:
        doc["crm_db_synced_at"] = _now_iso()
        return True

    saved, _ = mutate_pipeline(market_user_id, mark_synced, username=username)
    return saved


def repair_all_pipelines() -> dict[str, Any]:
    repaired = 0
    for doc in _iter_pipeline_docs():
        uid = int(doc.get("market_user_id") or 0)
        if uid <= 0:
            continue
        repair_pipeline_crm(uid, username=str(doc.get("username") or ""))
        repaired += 1
    return {"repaired": repaired}


def record_reconciliation(
    market_user_id: int,
    *,
    amount_yuan: str,
    order_ref: str,
    username: str = "",
    source: str = "manual",
) -> dict[str, Any]:
    """记录回款事实；仅同一订单的已确认签收可以完成交付闭环。"""
    from app.domain.shared_services.user_cs_delivery_signoff import confirmed_delivery

    uid = int(market_user_id)
    amount = str(amount_yuan or "").strip()
    ref = str(order_ref or "").strip()

    def reconcile(doc: dict[str, Any]) -> bool:
        if ref and confirmed_delivery(doc, ref):
            apply_pipeline_stage(doc, "reconciled", source, "签收订单已回款核销")
        doc["reconciliation"] = {
            "status": "reconciled",
            "amount_yuan": amount,
            "order_ref": ref,
            "reconciled_at": _now_iso(),
            "source": str(source or "manual").strip(),
        }
        return True

    saved, _ = mutate_pipeline(uid, reconcile, username=username)
    logger.info(
        "回款核销完成 uid=%s amount=%s order_ref=%s source=%s",
        uid,
        amount,
        ref,
        source,
    )
    return saved


def build_closed_loop_status(market_user_id: int, *, username: str = "") -> dict[str, Any]:
    """输出「订单 → 交付 → 签收 → 回款核销」闭环状态，供 AGI 编排层观察。"""
    doc = load_pipeline(int(market_user_id), username=username)
    stage = str(doc.get("stage") or "idle")
    from app.domain.shared_services.user_cs_delivery_signoff import confirmed_delivery

    rec = doc.get("reconciliation")
    rec = rec if isinstance(rec, dict) else {}
    reconciled = rec.get("status") == "reconciled"
    order_ref = rec.get("order_ref")
    receipt = confirmed_delivery(doc, order_ref if reconciled else None)
    delivered = bool(receipt and (not reconciled or order_ref))
    closed = delivered and reconciled
    if closed:
        stage = "reconciled"
    return {
        "market_user_id": int(market_user_id),
        "stage": stage,
        "stage_label": _STAGE_LABELS.get(stage, stage),
        "delivered": delivered,
        "signoff": {
            "signoff_id": (receipt or {}).get("signoff_id"),
            "confirmed_at": (receipt or {}).get("confirmed_at"),
            "order_ref": (receipt or {}).get("order_ref"),
        },
        "reconciled": reconciled,
        "reconciliation": rec,
        "closed": closed,
    }


__all__ = [
    "PIPELINE_STAGES",
    "PipelineCrmGateError",
    "_STAGE_ORDER",
    "_pipeline_roots",
    "analyze_customer_pipeline",
    "auto_advance_pipeline_if_ready",
    "build_closed_loop_status",
    "build_pipeline_funnel_summary",
    "list_pipeline_client_summaries",
    "load_pipeline",
    "mutate_pipeline",
    "record_reconciliation",
    "repair_all_pipelines",
    "repair_pipeline_crm",
    "save_pipeline",
    "set_pipeline_stage",
    "update_pipeline_progress",
]
