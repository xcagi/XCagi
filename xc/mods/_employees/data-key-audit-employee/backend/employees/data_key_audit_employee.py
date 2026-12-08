"""Deliver the actual installed module's audit result to the employee ledger."""

from app.mod_sdk.data_key_audit import run_installed


def run(payload, ctx):
    if payload.get("action", "audit") not in ("audit", "run"):
        return {"ok": False, "error": "仅支持主键审计", "items": []}
    try:
        result = run_installed(payload)
    except (PermissionError, ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc), "items": []}
    return {
        "ok": True,
        "summary": f"已审计 {result['record_count']} 条记录，结论：{result['verdict']}",
        "items": [result],
        "warnings": ["存在待复核记录"] if result["verdict"] == "review_required" else [],
        "error": "",
        "meta": {"handler": "direct_python", "action": "audit"},
    }
