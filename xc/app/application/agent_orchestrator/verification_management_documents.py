"""Independent original management document directory readback."""

from typing import Any

from app.application.agent_orchestrator.verification_receipt_shape import _report


def _management_documents(step: Any, output: dict[str, Any]) -> dict[str, Any]:
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
    from app.mod_sdk.duty_roster import load_duty_roster_document
    from app.mod_sdk.employee_specialized_tools import _FHD_ROOT, get_employee_tools

    source = "management_document_directory"
    employee = step.params["employee_id"]
    skill = step.params["input"].get("management_skill_id")
    data = output.get("data") or {}
    if (
        not isinstance(skill, str)
        or not isinstance(data, dict)
        or load_duty_roster_document().get("management_skill_owners", {}).get(skill) != employee
        or "list_docs" not in get_employee_tools(skill)
        or data.get("management_skill_id") != skill
        or data.get("employee_id") != employee
        or output.get("employee_id") != employee
        or output.get("success") is not True
        or data.get("success") is not True
    ):
        return _report("failed", "management_skill_receipt_mismatch", source)
    result = data.get("result") or {}
    outputs = result.get("outputs") if isinstance(result, dict) else None
    if (
        not isinstance(outputs, list)
        or result.get("task") != step.params.get("task")
        or result.get("handlers") != ["specialized"]
        or len(outputs) != 1
        or not isinstance(outputs[0], dict)
        or outputs[0].get("handler") != "specialized"
        or outputs[0].get("ok") is not True
    ):
        return _report("failed", "management_skill_receipt_mismatch", source)
    payload = outputs[0].get("output") or {}
    # Re-enumerate the same fixed host document roots. The employee receipt
    # cannot select a directory or supply the expected document list.
    directories = [_FHD_ROOT / "docs", _FHD_ROOT.parent / "docs"]
    if not any(path.is_dir() for path in directories) or any(
        path.is_symlink() for path in directories
    ):
        return _report("inconclusive", "management_documents_unavailable", source)
    try:
        names = sorted(
            {
                str(item.relative_to(_FHD_ROOT.parent))
                for directory in directories
                for item in directory.rglob("*.md")
                if item.is_file() and not item.is_symlink()
            }
        )
    except OSError:
        return _report("inconclusive", "management_documents_unavailable", source)
    if (
        not isinstance(payload, dict)
        or payload.get("ok") is not True
        or payload.get("docs") != names
    ):
        return _report("failed", "management_document_directory_changed", source)
    return _report(
        "verified",
        "management_document_directory_verified",
        source,
        employee_id=employee,
        management_skill_id=skill,
        document_count=len(names),
        documents_sha256=canonical_digest(names),
    )
