"""Build the receipt for a workflow signal handled by this installed package."""

from app.mod_sdk.mods_bus import workflow_employee_entry


def acknowledge(root, employee_id, payload, supported, describe):
    payload = payload or {}
    action = str(payload.get("action") or "status").strip() or "status"
    if action == "status":
        return workflow_employee_entry(root, employee_id)["status"]
    meta = {"employee_id": employee_id}
    if action == supported:
        summary, items, fields = describe(payload)
        meta.update(fields)
        error = ""
    else:
        error = f"不支持的 action: {action}"
        summary, items = error[:400], []
        meta["supported"] = ["status", supported]
    return {
        "ok": not error,
        "summary": summary,
        "items": items,
        "warnings": [],
        "error": error[:1000],
        "meta": meta,
    }
