#!/usr/bin/env python3
"""从显式选择的受信仪表盘发布工作目录同步机器可读时间轨图。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
FHD_ROOT = SCRIPT_DIR.parent.parent
EXTRACT_MJS = SCRIPT_DIR / "extract_time_rail_graph.mjs"
OUT_JSON = FHD_ROOT / "config" / "time_rail_workflow_graph.json"
GRAPH_SOURCE = "docs/xcagi-dashboard/emp-wf-radial-graph.js"
GRAPH_COPY = "docs/xcagi-dashboard/time_rail_workflow_graph.json"


def main() -> int:
    # Explicit staging input only: do not discover an old checkout or mutate
    # the installed production release by default.
    configured = (os.environ.get("XCAGI_DASHBOARD_ASSETS_ROOT") or "").strip()
    if not configured:
        print("ERROR: set XCAGI_DASHBOARD_ASSETS_ROOT to an approved dashboard staging directory", file=sys.stderr)
        return 1
    root = Path(configured).expanduser().resolve()
    js_src = root / GRAPH_SOURCE
    dashboard_copy = root / GRAPH_COPY
    if js_src.resolve() != js_src or not js_src.is_file():
        print(f"ERROR: missing or non-regular {js_src}", file=sys.stderr)
        return 1
    if dashboard_copy.resolve() != dashboard_copy:
        print(f"ERROR: non-regular {dashboard_copy}", file=sys.stderr)
        return 1
    if not EXTRACT_MJS.is_file():
        print(f"ERROR: missing {EXTRACT_MJS}", file=sys.stderr)
        return 1

    proc = subprocess.run(
        ["node", str(EXTRACT_MJS), str(js_src)],
        check=True,
        capture_output=True,
        text=True,
    )
    doc = json.loads(proc.stdout)
    doc["source"] = GRAPH_SOURCE
    doc["schema"] = "time_rail_workflow_graph/v1"

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    OUT_JSON.write_text(payload, encoding="utf-8")
    dashboard_copy.write_text(payload, encoding="utf-8")

    print(
        f"[ok] wrote {OUT_JSON} ({len(doc.get('nodes') or [])} nodes, {len(doc.get('edges') or [])} edges)"
    )
    print(f"[ok] mirrored {dashboard_copy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
