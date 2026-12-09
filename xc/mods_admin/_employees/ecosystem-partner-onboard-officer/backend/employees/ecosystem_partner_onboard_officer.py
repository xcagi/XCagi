"""Deterministic, read-only partner-onboarding readiness audit."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

EMPLOYEE_ID = "ecosystem-partner-onboard-officer"
_REQUIRED = ("partner_id", "partner_name", "tenant_id", "sso_mode", "permissions", "first_goal")
_SENSITIVE = {"token", "secret", "password", "api_key", "access_token", "private_key"}


def _sensitive_paths(value: Any, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key).strip()
            path = f"{prefix}.{name}".strip(".")
            if name.lower() in _SENSITIVE:
                found.append(path)
            found.extend(_sensitive_paths(item, path))
    elif isinstance(value, list):
        for index, item in enumerate(value[:200]):
            found.extend(_sensitive_paths(item, f"{prefix}[{index}]"))
    return found[:100]


def _failure(message: str, code: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "failed",
        "summary": message[:500],
        "error_code": code,
        "evidence": [],
        "read_only": True,
        "side_effects": [],
    }


def run(payload: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Audit a supplied partner profile; never provisions tenants or SSO."""

    data = dict(payload or {})
    solution_action = data.get("action") in ("review_solution_intake", "assess_solution_scope")
    questionnaire = data.get("confirmed_questionnaire", {}) if solution_action else {}
    if not isinstance(questionnaire, dict) or not all(isinstance(v, str) for v in questionnaire.values()):
        return _failure("问卷业务字段无效", "invalid_solution_intake")
    reviewed = {}
    if questionnaire:
        encoded = json.dumps(questionnaire, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        reviewed["questionnaire_sha256"] = hashlib.sha256(encoded).hexdigest()
    if data.get("action") == "review_solution_intake":
        requirements = data.get("requirements")
        known = data.get("known_fields")
        source = data.get("solution_source")
        if not (isinstance(requirements, str) and requirements.strip() and isinstance(known, list)
                and isinstance(source, dict) and source.get("requirements_sha256")):
            return _failure("缺少已确认的需求或工单", "incomplete_solution_intake")
        # The questionnaire has explicit answers. For free-form requests, ask
        # only for relevant implementation facts without an identifiable answer.
        requirements += "\n" + "\n".join(questionnaire[key] for key in
                ("日常在忙", "最想改善", "流程步骤", "最费时间/易出错", "补充") if key in questionnaire)
        needs_system = re.search(r"对接|集成|打通|同步|接口|integration", requirements, re.I)
        named_system = re.search(r"ERP|WMS|CRM|MES|SAP|金蝶|用友|企微|钉钉|不.{0,3}(?:需|用).{0,3}(?:对接|集成|同步|接口)", requirements, re.I)
        deadline = re.search(r"(?:[0-9一二三四五六七八九十两]+[个 ]?[天周月季度年]|本周|下周|下月|本月|月底|年底|明年|下季度|未定|待定|暂未确定|不急)", requirements)
        needs_sample = re.search(r"模板|单据|报表|标签|表格|导入|文件格式|template|spreadsheet", requirements, re.I)
        supplied_sample = re.search(r"(?:样例|示例|样本|样式)(?:说明)?[：:]\s*[^（(—\s]|(?<![a-z0-9])(?:xlsx?|csv|pdf|json)(?![a-z0-9])", requirements, re.I)
        checks = (("integration", needs_system and not named_system), ("schedule", not deadline),
                  ("sample", needs_sample and not supplied_sample))
        return {"ok": True, "status": "intake_reviewed", "solution_source": source, **reviewed,
                "missing_fields": [key for key, needed in checks if needed and key not in known],
                "read_only": True, "side_effects": []}
    if data.get("action") == "assess_solution_scope":
        review = data.get("review") or {}
        source = data.get("solution_source") or {}
        if (
            not isinstance(review, dict)
            or not isinstance(source, dict)
            or not source.get("requirements_sha256")
            or not data.get("customer_service_run_id")
            or not data.get("requirements")
            or not all(isinstance(review.get(k), str) and review[k].strip()
                       for k in ("scope", "acceptance", "dependencies"))
        ):
            return _failure("缺少原需求、客服回执或交付评估材料", "incomplete_solution_brief")
        assessment = "\n".join(("交付范围：" + review["scope"], "验收标准：" + review["acceptance"],
                                "资源与依赖：" + review["dependencies"]))
        return {"ok": True, "status": "assessed", "assessment": assessment, **reviewed,
                "customer_service_run_id": data["customer_service_run_id"],
                **({"customer_answers": data["customer_answers"]} if data.get("customer_answers") else {}),
                "requirements_sha256": source["requirements_sha256"],
                "read_only": True, "side_effects": []}
    if str(data.get("action") or "audit_partner_readiness") != "audit_partner_readiness":
        return _failure("unsupported action", "unsupported_action")
    sensitive = _sensitive_paths(data)
    if sensitive:
        return _failure("输入包含禁止收集的密钥字段", "sensitive_input_blocked")
    profile = data.get("partner_profile")
    if not isinstance(profile, dict):
        return _failure("partner_profile object is required", "missing_partner_profile")

    missing = [field for field in _REQUIRED if profile.get(field) in (None, "", [], {})]
    permissions = profile.get("permissions") if isinstance(profile.get("permissions"), list) else []
    issues: list[dict[str, str]] = [
        {"code": "missing_field", "path": f"partner_profile.{field}"} for field in missing
    ]
    if profile.get("tenant_id") and not bool(profile.get("tenant_isolated")):
        issues.append(
            {"code": "tenant_isolation_unproven", "path": "partner_profile.tenant_isolated"}
        )
    if "admin" in {str(value).strip().lower() for value in permissions}:
        issues.append({"code": "overbroad_permission", "path": "partner_profile.permissions"})
    status = "approved" if not issues else "rejected"
    partner_id = str(profile.get("partner_id") or "?").strip()[:160]
    return {
        "ok": True,
        "status": status,
        "summary": (
            f"伙伴 {partner_id} 的接入资料已完成只读核对："
            f"{len(_REQUIRED) - len(missing)}/{len(_REQUIRED)} 个核心字段完整，"
            f"发现 {len(issues)} 个阻塞项；未创建租户或 SSO。"
        ),
        "partner_id": partner_id,
        "missing_fields": missing,
        "issues": issues,
        "ready_for_onboarding": not issues,
        "permission_count": len(permissions),
        "evidence": [f"input.partner_profile.{field}" for field in _REQUIRED],
        "read_only": True,
        "side_effects": [],
        "meta": {"employee_id": EMPLOYEE_ID, "contract_version": "1.0"},
    }
