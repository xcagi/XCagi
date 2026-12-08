"""Audit user-supplied CSV business identifiers without changing any source."""

from __future__ import annotations

import csv
import hashlib
import io
import json

MAX_CHARS = 200_000
MAX_ROWS = 2_000
MAX_COLUMNS = 100
MAX_KEYS = 5


def audit(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("需要结构化输入")
    raw = payload.get("csv_text")
    keys = payload.get("key_columns")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_CHARS:
        raise ValueError("CSV 文本不能为空且不得超过 200000 字符")
    if (
        not isinstance(keys, list)
        or not 1 <= len(keys) <= MAX_KEYS
        or any(not isinstance(key, str) or not key.strip() for key in keys)
    ):
        raise ValueError("请指定 1 至 5 个主键列")
    keys = [key.strip() for key in keys]
    if len(set(keys)) != len(keys):
        raise ValueError("主键列不能重复")
    reader = csv.reader(io.StringIO(raw.removeprefix("\ufeff"), newline=""), strict=True)
    seen: dict[tuple[str, ...], list[int]] = {}
    missing: list[int] = []
    count = 0
    try:
        header = [cell.strip() for cell in next(reader, [])]
        if (
            not 1 <= len(header) <= MAX_COLUMNS
            or not all(header)
            or len(set(header)) != len(header)
            or any(key not in header for key in keys)
        ):
            raise ValueError("表头缺失、重复或不含所选主键")
        indexes = [header.index(key) for key in keys]
        for row in reader:
            count += 1
            if count > MAX_ROWS:
                raise ValueError("每次最多审计 2000 条记录")
            if len(row) != len(header):
                raise ValueError(f"第 {count} 条数据记录列数不一致")
            # Preserve identifiers as strings, including case and leading zeros.
            composite = tuple(row[index].strip() for index in indexes)
            if not all(composite):
                missing.append(count)
            else:
                seen.setdefault(composite, []).append(count)
    except csv.Error as exc:
        raise ValueError("CSV 格式不合法") from exc
    if not count:
        raise ValueError("CSV 不含数据记录")
    groups = [rows for rows in seen.values() if len(rows) > 1]
    groups.sort(key=lambda rows: rows[0])
    digest = hashlib.sha256(
        json.dumps([raw, keys], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    # Return data-record ordinals, not identifiers, and never persist raw data here.
    return {
        "schema": "business_key_audit.v1",
        "source_sha256": digest,
        "key_columns": keys,
        "record_count": count,
        "missing_key_records": missing,
        "duplicate_groups": groups,
        "duplicate_record_count": sum(len(rows) for rows in groups),
        "verdict": "review_required" if missing or groups else "pass",
        "record_index_base": 1,
        "source_modified": False,
    }
