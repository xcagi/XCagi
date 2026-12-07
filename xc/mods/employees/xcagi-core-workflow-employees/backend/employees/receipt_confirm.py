"""收货确认反馈回执。"""

from pathlib import Path

from app.mod_sdk.mods_bus import import_mod_backend_py

EMPLOYEE_ID = "receipt_confirm"
_ROOT = Path(__file__).resolve().parents[2]


def _describe(payload):
    detail = str(payload.get("detail") or payload.get("line") or "")[:300]
    return "已记录客户业务进程占位", [{"detail": detail}] if detail else [], {}


async def run(payload, ctx):
    ack = import_mod_backend_py(str(_ROOT), _ROOT.name, "acknowledgement")
    return ack.acknowledge(_ROOT, EMPLOYEE_ID, payload, "feedback_ack", _describe)
