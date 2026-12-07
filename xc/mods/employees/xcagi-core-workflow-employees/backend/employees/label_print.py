"""标签打印信号回执。"""

from pathlib import Path

from app.mod_sdk.mods_bus import import_mod_backend_py

EMPLOYEE_ID = "label_print"
_ROOT = Path(__file__).resolve().parents[2]


def _describe(payload):
    line = str(payload.get("line") or "")[:200]
    summary = "已记录标签/打印信号" + (f"：{line[:80]}" if line else "")
    return summary, [{"line": line}] if line else [], {"action": "signal_ack"}


async def run(payload, ctx):
    ack = import_mod_backend_py(str(_ROOT), _ROOT.name, "acknowledgement")
    return ack.acknowledge(_ROOT, EMPLOYEE_ID, payload, "signal_ack", _describe)
