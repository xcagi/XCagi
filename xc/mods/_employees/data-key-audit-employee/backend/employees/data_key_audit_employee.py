"""Deliver the actual installed module's audit result to the employee ledger."""


def run(payload, ctx):
    if payload.get("action", "audit") not in ("audit", "run"):
        return {"ok": False, "error": "仅支持主键审计", "items": []}
    audit = ctx.get("run_data_key_audit")
    if not callable(audit):
        return {
            "ok": False, "error_code": "tool_permission_denied",
            "error": "缺少宿主主键审计执行授权", "items": [],
        }
    try:
        result = audit(payload)
    except PermissionError:
        return {
            "ok": False, "error_code": "tool_permission_denied",
            "error": "当前账号无权使用该模块或模块未启用", "items": [],
        }
    except OSError:
        return {
            "ok": False, "error_code": "data_key_audit_install_unavailable",
            "error": "模块安装状态暂不可用，请稍后重试", "items": [],
        }
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "items": []}
    return {
        "ok": True,
        "summary": f"已审计 {result['record_count']} 条记录，结论：{result['verdict']}",
        "items": [result],
        "warnings": ["存在待复核记录"] if result["verdict"] == "review_required" else [],
        "error": "",
        "meta": {"handler": "direct_python", "action": "audit"},
    }
