# CI SSOT: generated from xc/config/duty_roster.json + xc/{mods,mods_admin}/_employees/*/manifest.json — DO NOT EDIT BY HAND
"""与前端 AdminDutyEmployeeGraph 编制矩阵对齐的岗位 ID（单一后端来源）。"""

from __future__ import annotations

from typing import Dict, List, Optional

# CI SSOT BEGIN
YUANGON_AREAS: Dict[str, Dict[str, object]] = {
    "site-and-marketing": {
        "label": "对外网站与 SEO",
        "ids": [
            "site-content-editor",
            "daily-orchestrator",
        ],
    },
    "server-and-ops": {
        "label": "服务器与运维",
        "ids": [
            "daily-orchestrator",
            "deploy-release-officer",
            "security-secrets-guard",
            "doc-knowledge-curator",
        ],
    },
    "modstore-backend": {
        "label": "MODstore 后端",
        "ids": [
            "top-architect",
            "employee-interview-assistant",
            "payment-billing-reconciler",
        ],
    },
    "modstore-frontend": {
        "label": "MODstore 前端",
        "ids": [
            "top-architect",
            "intake-dispatcher",
        ],
    },
    "platform-core": {
        "label": "平台核心",
        "ids": [
            "top-architect",
            "doc-knowledge-curator",
            "test-qa-runner",
            "daily-orchestrator",
            "intake-dispatcher",
            "user-customer-service-officer",
            "deploy-release-officer",
        ],
    },
    "quality-and-docs": {
        "label": "质量与文档",
        "ids": [
            "test-qa-runner",
            "doc-knowledge-curator",
            "employee-interview-assistant",
        ],
    },
    "craft-workshop": {
        "label": "制作车间",
        "ids": [
            "intake-dispatcher",
            "top-architect",
            "test-qa-runner",
            "deploy-release-officer",
            "daily-orchestrator",
        ],
    },
    "partner-ecosystem": {
        "label": "生态伙伴 O-B",
        "ids": [
            "ecosystem-partner-onboard-officer",
            "payment-billing-reconciler",
        ],
    },
}
# CI SSOT END

# CI SSOT BEGIN
SIX_LINE_DEPARTMENTS: Dict[str, Dict[str, object]] = {
    "ops_acquisition": {
        "label": "市场营销部",
        "five_line_id": "ops_acquisition",
        "subzones": {
            "public-acquisition": {
                "label": "公域获客 O1",
                "ids": [
                    "site-content-editor",
                ],
            },
            "crm-pipeline": {
                "label": "CRM 与商机 O2-O3",
                "ids": [
                    "user-customer-service-officer",
                    "intake-dispatcher",
                    "top-architect",
                ],
            },
            "billing": {
                "label": "收费对账 O4/O10",
                "ids": [
                    "payment-billing-reconciler",
                ],
            },
            "delivery-feedback": {
                "label": "交付反馈签收 O5/O7-O8",
                "ids": [
                    "deploy-release-officer",
                    "test-qa-runner",
                    "user-customer-service-officer",
                ],
            },
        },
    },
    "ops_partner": {
        "label": "商务合作部",
        "five_line_id": "ops_partner",
        "subzones": {
            "partner-onboard": {
                "label": "生态接入 B1",
                "ids": [
                    "ecosystem-partner-onboard-officer",
                ],
            },
            "joint-catalog": {
                "label": "联合 catalog B2",
                "ids": [
                    "ecosystem-partner-onboard-officer",
                ],
            },
            "delivery-bridge": {
                "label": "生态交付 B3",
                "ids": [
                    "ecosystem-partner-onboard-officer",
                ],
            },
            "investor-portal": {
                "label": "投资方视图 B4",
                "ids": [
                    "ecosystem-partner-onboard-officer",
                ],
            },
            "revenue-share": {
                "label": "分润对账 B5",
                "ids": [
                    "payment-billing-reconciler",
                ],
            },
        },
    },
    "prod_web": {
        "label": "数字平台部",
        "five_line_id": "prod_web",
        "subzones": {
            "static-site": {
                "label": "营销静态 P1a",
                "ids": [
                    "site-content-editor",
                    "daily-orchestrator",
                ],
            },
            "market-spa": {
                "label": "市场 SPA P1b",
                "ids": [
                    "top-architect",
                ],
            },
            "workbench": {
                "label": "工作台 P1c",
                "ids": [
                    "intake-dispatcher",
                    "daily-orchestrator",
                    "top-architect",
                ],
            },
            "modstore-api": {
                "label": "MODstore 后端 P1d",
                "ids": [
                    "top-architect",
                    "employee-interview-assistant",
                ],
            },
            "docs-seo": {
                "label": "文档 SEO P1e",
                "ids": [
                    "doc-knowledge-curator",
                    "site-content-editor",
                ],
            },
            "nginx-deploy": {
                "label": "nginx 部署 P1f",
                "ids": [
                    "daily-orchestrator",
                    "deploy-release-officer",
                ],
            },
        },
    },
    "prod_mod": {
        "label": "智能应用研发部",
        "five_line_id": "prod_mod",
        "subzones": {
            "craft-pipeline": {
                "label": "Craft 13 步 P2",
                "ids": [
                    "intake-dispatcher",
                    "top-architect",
                    "test-qa-runner",
                    "deploy-release-officer",
                    "daily-orchestrator",
                ],
            },
            "sandbox-catalog": {
                "label": "沙盒 catalog P3",
                "ids": [
                    "test-qa-runner",
                    "top-architect",
                    "doc-knowledge-curator",
                ],
            },
            "mod-ota": {
                "label": "Mod OTA P6",
                "ids": [
                    "deploy-release-officer",
                ],
            },
            "roster-quality": {
                "label": "编制质检",
                "ids": [
                    "employee-interview-assistant",
                ],
            },
        },
    },
    "prod_software": {
        "label": "软件研发部",
        "five_line_id": "prod_software",
        "subzones": {
            "core-coding": {
                "label": "核心编码 P2",
                "ids": [
                    "top-architect",
                ],
            },
            "testing": {
                "label": "自动测试 P3",
                "ids": [
                    "test-qa-runner",
                    "top-architect",
                ],
            },
            "build-release": {
                "label": "构建发布 P4-P5",
                "ids": [
                    "deploy-release-officer",
                    "test-qa-runner",
                ],
            },
            "ota-monitor": {
                "label": "OTA 监控 P6-P7",
                "ids": [
                    "deploy-release-officer",
                    "daily-orchestrator",
                ],
            },
            "orchestration": {
                "label": "编排迭代 P9-P10",
                "ids": [
                    "daily-orchestrator",
                    "intake-dispatcher",
                    "test-qa-runner",
                ],
            },
        },
    },
    "shared_retention": {
        "label": "安全治理部",
        "five_line_id": "shared_retention",
        "subzones": {
            "ttl-janitor": {
                "label": "TTL 清理 R1",
                "ids": [
                    "doc-knowledge-curator",
                ],
            },
            "commit-guards": {
                "label": "提交门禁 R2",
                "ids": [
                    "security-secrets-guard",
                ],
            },
            "legacy-archive": {
                "label": "legacy 归档 R3",
                "ids": [
                    "doc-knowledge-curator",
                ],
            },
            "alert-cve": {
                "label": "告警 CVE R4",
                "ids": [
                    "daily-orchestrator",
                    "security-secrets-guard",
                ],
            },
        },
    },
}
# CI SSOT END


# CI SSOT BEGIN
RETIRED_DUTY_EMPLOYEE_IDS: List[str] = [
    "artifact-generator",
    "change-request-auditor",
    "code-validator",
    "dbops-engineer",
    "delivery-receipt-officer",
    "ecosystem-delivery-reporter",
    "ecosystem-investor-portal-officer",
    "ecosystem-joint-catalog-officer",
    "ecosystem-revenue-share-reconciler",
    "employee-pack-curator",
    "employee-pack-quality-interviewer",
    "employee-planner",
    "enterprise-adoption-officer",
    "fhd-core-maintainer",
    "flask-entry-keeper",
    "github-pr-gatekeeper",
    "hex-quality-assessor",
    "host-checker",
    "intent-analyst",
    "java-payment-bridge-officer",
    "legacy-archive-curator",
    "llm-ops-engineer",
    "log-monitor-incident",
    "market-frontend-dev",
    "marketing-site-builder",
    "miniapp-builder",
    "mobile-android-release-officer",
    "mobile-ios-release-officer",
    "mods-and-eskill-curator",
    "modstore-backend-api",
    "nginx-config-engineer",
    "pack-registrar",
    "push-update-context-officer",
    "quality-validator",
    "retention-officer",
    "sandbox-tester",
    "script-binder",
    "self-checker",
    "seo-sitemap-curator",
    "task-router-officer",
    "vibe-coding-maintainer",
    "workbench-ux-stylist",
    "workflow-automator",
]
# CI SSOT END

# CI SSOT BEGIN
MANAGEMENT_SKILL_OWNERS: Dict[str, str] = {
    "artifact-generator": "top-architect",
    "change-request-auditor": "test-qa-runner",
    "code-validator": "test-qa-runner",
    "dbops-engineer": "daily-orchestrator",
    "delivery-receipt-officer": "deploy-release-officer",
    "ecosystem-delivery-reporter": "ecosystem-partner-onboard-officer",
    "ecosystem-investor-portal-officer": "ecosystem-partner-onboard-officer",
    "ecosystem-joint-catalog-officer": "ecosystem-partner-onboard-officer",
    "ecosystem-revenue-share-reconciler": "payment-billing-reconciler",
    "employee-pack-curator": "employee-interview-assistant",
    "employee-pack-quality-interviewer": "employee-interview-assistant",
    "employee-planner": "intake-dispatcher",
    "enterprise-adoption-officer": "user-customer-service-officer",
    "fhd-core-maintainer": "top-architect",
    "flask-entry-keeper": "daily-orchestrator",
    "github-pr-gatekeeper": "test-qa-runner",
    "hex-quality-assessor": "test-qa-runner",
    "host-checker": "daily-orchestrator",
    "intent-analyst": "intake-dispatcher",
    "java-payment-bridge-officer": "top-architect",
    "legacy-archive-curator": "doc-knowledge-curator",
    "llm-ops-engineer": "daily-orchestrator",
    "log-monitor-incident": "daily-orchestrator",
    "market-frontend-dev": "top-architect",
    "marketing-site-builder": "site-content-editor",
    "miniapp-builder": "top-architect",
    "mobile-android-release-officer": "deploy-release-officer",
    "mobile-ios-release-officer": "deploy-release-officer",
    "mods-and-eskill-curator": "doc-knowledge-curator",
    "modstore-backend-api": "top-architect",
    "nginx-config-engineer": "daily-orchestrator",
    "pack-registrar": "deploy-release-officer",
    "push-update-context-officer": "deploy-release-officer",
    "quality-validator": "test-qa-runner",
    "retention-officer": "doc-knowledge-curator",
    "sandbox-tester": "test-qa-runner",
    "script-binder": "top-architect",
    "self-checker": "top-architect",
    "seo-sitemap-curator": "site-content-editor",
    "task-router-officer": "daily-orchestrator",
    "vibe-coding-maintainer": "top-architect",
    "workbench-ux-stylist": "intake-dispatcher",
    "workflow-automator": "top-architect",
}
# CI SSOT END


def is_retired_duty_employee_id(pkg_id: Optional[str]) -> bool:
    return normalize_employee_pack_id(pkg_id) in RETIRED_DUTY_EMPLOYEE_IDS


def is_restricted_market_package(pkg_id: Optional[str], artifact: Optional[str]) -> bool:
    return is_retired_duty_employee_id(pkg_id) or is_planned_duty_employee_pack(pkg_id, artifact)


def all_planned_employee_ids() -> frozenset[str]:
    ids: List[str] = []
    for block in YUANGON_AREAS.values():
        ids.extend(block["ids"])  # type: ignore[arg-type]
    return frozenset(ids)


def yuangon_area_for_pkg(pkg_id: str) -> Optional[str]:
    """编制矩阵中 ``pkg_id`` 所属区域目录名（``yuangon/<area>/…`` 第一段），未知返回 ``None``。"""
    pid = str(pkg_id or "").strip()
    if not pid:
        return None
    for area_key, block in YUANGON_AREAS.items():
        raw_ids = block.get("ids")
        ids = raw_ids if isinstance(raw_ids, list) else []
        if pid in ids:
            return str(area_key)
    return None


def is_planned_duty_employee_pack(pkg_id: Optional[str], artifact: Optional[str]) -> bool:
    """编制矩阵内的 ``employee_pack``：运维/管理侧在岗岗位，不参与公开市场展示。"""
    if str(artifact or "").strip() != "employee_pack":
        return False
    pid = str(pkg_id or "").strip()
    return bool(pid) and pid.lower() in all_planned_employee_ids()


def is_planned_duty_employee_id(pkg_id: Optional[str]) -> bool:
    """编制矩阵内的任意岗位 ID（含非 employee_pack 的内部岗）。"""
    pid = str(pkg_id or "").strip()
    return bool(pid) and pid.lower() in all_planned_employee_ids()


def is_store_employee_pack(pkg_id: Optional[str], artifact: Optional[str]) -> bool:
    """商店员工包（非编制内）：公开市场可上架的 employee_pack。"""
    if str(artifact or "").strip() != "employee_pack":
        return False
    return bool(normalize_employee_pack_id(pkg_id)) and not is_restricted_market_package(
        pkg_id, artifact
    )


def normalize_employee_pack_id(pkg_id: Optional[str]) -> str:
    """规范化员工包 ID（strip + lower），空值返回空串。"""
    return str(pkg_id or "").strip().lower()


def employee_partition_meta(
    pkg_id: Optional[str] = None,
    artifact: Optional[str] = None,
) -> Dict[str, object]:
    """员工分区元数据（供 employee_runtime / market_shared 使用）。

    ``pkg_id`` / ``artifact`` 为可选参数，调用方 historically 传入但函数体
    不依赖它们——保留参数仅为兼容既有调用点（employee_api / employee_runtime /
    duty_employee_registry / market_routes）。
    """
    meta: Dict[str, object] = {
        "planned_ids": all_planned_employee_ids(),
        "areas": dict(YUANGON_AREAS),
        "departments": dict(SIX_LINE_DEPARTMENTS),
    }
    if pkg_id:
        meta["pkg_id"] = str(pkg_id)
    if artifact:
        meta["artifact"] = str(artifact)
    return meta
