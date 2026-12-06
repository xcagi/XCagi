from __future__ import annotations

import csv
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Optional

from app.mod_sdk.host_services import resolve_table_spec


async def convert_file(
    src_path: Path,
    output_path: Path,
    *,
    template_path: Optional[Path] = None,
    payload: Dict[str, Any],
    ctx: Dict[str, Any],
    rule_spec: Dict[str, Any],
) -> Dict[str, Any]:
    if "table_json" in (payload or {}):
        table = payload["table_json"]
        if not isinstance(table, dict):
            raise ValueError("table_json 必须为表格对象")
        declared_columns = table.get("columns", [])
        if not isinstance(declared_columns, list) or not all(
            isinstance(name, str) for name in declared_columns
        ):
            raise ValueError("table_json.columns 必须为字符串数组")
    else:
        table, _warnings = await resolve_table_spec(
            src_path, payload or {}, ctx or {}, rule_spec or {}, fmt="csv"
        )
    headers = table.get("columns") or []
    rows_in = table.get("rows")
    if not isinstance(rows_in, list):
        raise ValueError("JSON 缺少 rows 数组")
    if any(not isinstance(row, dict) for row in rows_in):
        raise ValueError("CSV rows 中的每一行必须为对象")
    column_keys = table.get("column_keys")
    if column_keys is None:
        columns = [str(c) for c in headers if str(c).strip()]
        if not columns and rows_in:
            columns = list(dict.fromkeys(key for row in rows_in for key in row))
    else:
        # The full reader preserves display headers separately from unique row keys.
        columns = headers
        if (
            not isinstance(column_keys, list)
            or not all(isinstance(key, str) and key for key in column_keys)
            or len(column_keys) < len(columns)
            or len(set(column_keys)) != len(column_keys)
        ):
            raise ValueError("CSV column_keys 与表头不匹配")

    output_dir = output_path.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "output.csv"
    if output_path.suffix.lower() == ".csv":
        csv_path = output_path
    elif str(rule_spec.get("default_output_relpath") or "").endswith(".csv"):
        csv_path = output_dir / Path(str(rule_spec.get("default_output_relpath"))).name

    delimiter = str((table.get("meta") or {}).get("delimiter") or payload.get("delimiter") or ",")
    encoding = "utf-8-sig"
    staging = NamedTemporaryFile(
        mode="w", dir=csv_path.parent, prefix=".csv-", encoding=encoding, newline="", delete=False
    )
    staged_path = Path(staging.name)
    try:
        with staging as fh:
            if column_keys is None:
                writer = csv.DictWriter(
                    fh, fieldnames=columns, extrasaction="ignore", delimiter=delimiter
                )
                writer.writeheader()
                writer.writerows(rows_in)
            else:
                positional = csv.writer(fh, delimiter=delimiter)
                source_tables = (table.get("document_facts") or {}).get("tables") or []
                if columns or rows_in or (source_tables and source_tables[0].get("records")):
                    positional.writerow(columns)
                for row in rows_in:
                    values = [row[key] for key in column_keys]
                    # The full reader pads missing trailing fields with None.
                    # Explicitly empty cells are empty strings and must survive.
                    while values and values[-1] is None:
                        values.pop()
                    positional.writerow(values)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(staged_path, csv_path)
    finally:
        staged_path.unlink(missing_ok=True)

    return {
        "output_path": str(csv_path),
        "row_count": len(rows_in),
        "column_count": len(columns),
        "delimiter": delimiter,
        "encoding": encoding,
        "output_schema": list(rule_spec.get("output_schema") or []),
    }
