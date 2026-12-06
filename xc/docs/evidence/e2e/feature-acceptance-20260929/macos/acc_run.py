#!/usr/bin/env python3
"""逐项驱动 macOS 验收：每项录一段 webm、一张结果截图、一份 run.log 与 draft-run.json。

前置：XCAGI_CAPABILITY_CATALOG 指向获准的公开能力证据目录；不读取历史平台默认路径。
用法：python3 acc_run.py [feature-id ...]   （缺省跑全部规格；界面操作严格串行）
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import acc_core as a
from acc_dsl import R
from acc_specs import SPECS

def names() -> dict:
    raw = os.environ.get("XCAGI_CAPABILITY_CATALOG")
    if not raw or not Path(raw).expanduser().is_file():
        raise SystemExit("BLOCKED: provide the approved public capability catalog via XCAGI_CAPABILITY_CATALOG")
    c = json.loads(Path(raw).expanduser().read_text(encoding="utf-8"))
    return {f["id"]: f["name"] for d in c["domains"] for m in d["modules"] for f in m["features"]}


def main(ids: list[str]):
    nm = names()
    selected = ids or list(SPECS)
    missing = set(selected) - (set(SPECS) & set(nm))
    if missing:
        raise SystemExit(f"BLOCKED: capabilities absent from specifications or approved catalog: {sorted(missing)}")
    ident = a.identity()
    p = a.Page()
    p.hook_net()
    summary = {}
    for fid in selected:
        p.ensure_front()
        p.go("/", wait=1.5)
        F = a.Feature(p, fid, nm.get(fid, fid))
        F.log(f"开始验收 {fid} {F.name}；被测 {ident}")
        F.rec_start()
        try:
            SPECS[fid](R(p, F))
        except Exception as exc:  # noqa: BLE001
            F.log(f"规格执行异常 {type(exc).__name__}: {exc}")
        time.sleep(1.0)
        F.shot("result")
        F.rec_stop("operation")
        d = F.finish(ident)
        summary[fid] = f"{d['status']} {d['passed']}/{d['passed'] + d['failed']}"
        print(f"== {fid}: {summary[fid]}", flush=True)
    p.close()
    print(json.dumps(summary, ensure_ascii=False, indent=0))


if __name__ == "__main__":
    main(sys.argv[1:])
