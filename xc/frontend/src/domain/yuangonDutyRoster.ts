// CI SSOT: generated from xc/config/duty_roster.json + xc/{mods,mods_admin}/_employees/*/manifest.json — DO NOT EDIT BY HAND
/**
 * 编制矩阵（CI SSOT 生成，禁止人手修改）。
 * 来源：xc/config/duty_roster.json + mods 与 mods_admin 的 _employees 下各 manifest.json
 * 生成命令：python scripts/dev/sync_duty_roster.py --generate --target frontend
 */

/**
 * 编制区域（与 FHD config/duty_roster.json areas 块一致）。
 */
export const YUANGON_AREAS: Record<string, { label: string; ids: string[] }> = {
  'site-and-marketing': {
    label: '对外网站与 SEO',
    ids: [
      'site-content-editor',
      'daily-orchestrator',
    ],
  },
  'server-and-ops': {
    label: '服务器与运维',
    ids: [
      'daily-orchestrator',
      'deploy-release-officer',
      'security-secrets-guard',
      'doc-knowledge-curator',
    ],
  },
  'modstore-backend': {
    label: 'MODstore 后端',
    ids: [
      'top-architect',
      'employee-interview-assistant',
      'payment-billing-reconciler',
    ],
  },
  'modstore-frontend': {
    label: 'MODstore 前端',
    ids: [
      'top-architect',
      'intake-dispatcher',
    ],
  },
  'platform-core': {
    label: '平台核心',
    ids: [
      'top-architect',
      'doc-knowledge-curator',
      'test-qa-runner',
      'daily-orchestrator',
      'intake-dispatcher',
      'user-customer-service-officer',
      'deploy-release-officer',
    ],
  },
  'quality-and-docs': {
    label: '质量与文档',
    ids: [
      'test-qa-runner',
      'doc-knowledge-curator',
      'employee-interview-assistant',
    ],
  },
  'craft-workshop': {
    label: '制作车间',
    ids: [
      'intake-dispatcher',
      'top-architect',
      'test-qa-runner',
      'deploy-release-officer',
      'daily-orchestrator',
    ],
  },
  'partner-ecosystem': {
    label: '生态伙伴 O-B',
    ids: [
      'ecosystem-partner-onboard-officer',
      'payment-billing-reconciler',
    ],
  },
}

export const MANAGEMENT_SKILL_OWNERS: Readonly<Record<string, string>> = {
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
  "workflow-automator": "top-architect"
}

/** 编制内全部员工包 ID（从 YUANGON_AREAS 聚合，用于工作台过滤与删除保护）。 */
export const ALL_PLANNED_YUANGON_PKG_IDS: ReadonlySet<string> = new Set(
  (Object.values(YUANGON_AREAS) as { ids: string[] }[]).flatMap((b) => b.ids),
)

/**
 * 编制员工中文名（来源于 mods 与 mods_admin 的 _employees 下各 manifest.json 的 name 字段）。
 */
export const YUANGON_PKG_ROLE_LABELS: Record<string, string> = {
  'daily-orchestrator': '每日编排员',
  'deploy-release-officer': '发布部署主管',
  'doc-knowledge-curator': '文档知识管理员',
  'ecosystem-partner-onboard-officer': '生态伙伴接入员',
  'employee-interview-assistant': '员工信息访谈员',
  'intake-dispatcher': '需求接入员',
  'payment-billing-reconciler': '支付账单对账员',
  'security-secrets-guard': '安全密钥守卫',
  'site-content-editor': '静态站内容编辑员',
  'test-qa-runner': '测试质量运行员',
  'top-architect': '顶级架构师员工',
  'user-customer-service-officer': '用户客服员工',
}

/**
 * 编制员工说明（来源于 mods 与 mods_admin 的 _employees 下各 manifest.json 的 description 字段）。
 */
export const YUANGON_PKG_DESCRIPTIONS: Record<string, string> = {
  'daily-orchestrator': '每日编排员工包：direct-python 子能力只读排序工作项；真实派工、分支、提交与审批仍由宿主受控链执行。',
  'deploy-release-officer': '编排 xiu-ci.com 全站的构建与发布流程，包含 Docker 镜像、腾讯云 Pages 部署、脚本维护；不写业务逻辑。',
  'doc-knowledge-curator': '维护 xiu-ci.com 与 MODstore 平台的全部文档资产：README、ESkill.md、docs/ 目录、需求/方案 Markdown，以及 yuangon/ 各员工 README 同步；可调用 py-doc-generator.xcemp 与 project-doc-generator.xcemp 辅助生成文档；不修改源码。员工包专属文档（fhd-employee-composition.md、员工制作增强设计方案.md、employee_publish_wizard.md、0003-artifacts-bundles-employee-packs.md）由 employee-pack-curator 全权负责，本员工不主动修改。',
  'ecosystem-partner-onboard-officer': 'O-B B1 生态伙伴 onboarding · 租户隔离 · 联合 SSO 与伙伴档案建档。',
  'employee-interview-assistant': '面向内部编制与协作场景：通过结构化提问与表单补全，帮助其他员工（及岗位包）补全元数据、能力说明、\n运行依赖与风险字段；不替代 HR 正式录用流程，不存储敏感个人身份信息于未授权位置。',
  'intake-dispatcher': '把外部输入（admin 自然语言下达、邮件、微信、客服工单、`mianshi/` 候补包、外部 webhook）规整成结构化 task，写入「待派发」队列；本岗只做语义解析与归一化，不直接选员工、不直接改业务代码。',
  'payment-billing-reconciler': '维护 MODstore 支付与账单模块：支付宝接口、订单管理、LLM 计费与订阅续费；对账只读为主，禁止直接写生产 DB。',
  'security-secrets-guard': '保护 xiu-ci.com 所有密钥、证书与敏感配置；进行依赖 CVE 扫描、CSP/Headers 审计；发现问题时告警，不自动修改生产配置。',
  'site-content-editor': '维护 xiu-ci.com 营销静态页面的内容、文案、图片引用与数据 JSON；不涉及服务器配置或后端逻辑。',
  'test-qa-runner': '负责全站测试套件的维护与执行：pytest 单元/集成测试、vitest 前端单测、Playwright E2E 测试、pre-commit hooks、覆盖率门禁、CI 工作流测试步骤、TypeScript 类型检查；输出测试结果并推动覆盖率达标；不修改被测源码。',
  'top-architect': '掌握 XCMAX/xc/MODstore/移动端/员工体系的全局架构地图，负责架构答疑、学习辅导、升级路线、ADR、跨端影响评审与风险拆解；默认只读分析，变更需派发给对应岗位执行。',
  'user-customer-service-officer': '面向终端用户的客服 AI 员工：绑定微信账号资产，在 Mac 本地协助沟通；首要能力为需求采集（询问客户需求并推送表单链接）。',
}

export type DutySubzone = { label: string; ids: string[] }
export type DutyDepartment = {
  label: string
  five_line_id: string
  reserved?: boolean
  subzones: Record<string, DutySubzone>
}

export const SIX_LINE_DEPARTMENTS: Record<string, DutyDepartment> = {
  ops_acquisition: {
    label: '市场营销部',
    five_line_id: 'ops_acquisition',
    subzones: {
      'public-acquisition': { label: '公域获客 O1', ids: [
        'site-content-editor',
      ] },
      'crm-pipeline': { label: 'CRM 与商机 O2-O3', ids: [
        'user-customer-service-officer',
        'intake-dispatcher',
        'top-architect',
      ] },
      'billing': { label: '收费对账 O4/O10', ids: [
        'payment-billing-reconciler',
      ] },
      'delivery-feedback': { label: '交付反馈签收 O5/O7-O8', ids: [
        'deploy-release-officer',
        'test-qa-runner',
        'user-customer-service-officer',
      ] },
    },
  },
  ops_partner: {
    label: '商务合作部',
    five_line_id: 'ops_partner',
    subzones: {
      'partner-onboard': { label: '生态接入 B1', ids: [
        'ecosystem-partner-onboard-officer',
      ] },
      'joint-catalog': { label: '联合 catalog B2', ids: [
        'ecosystem-partner-onboard-officer',
      ] },
      'delivery-bridge': { label: '生态交付 B3', ids: [
        'ecosystem-partner-onboard-officer',
      ] },
      'investor-portal': { label: '投资方视图 B4', ids: [
        'ecosystem-partner-onboard-officer',
      ] },
      'revenue-share': { label: '分润对账 B5', ids: [
        'payment-billing-reconciler',
      ] },
    },
  },
  prod_web: {
    label: '数字平台部',
    five_line_id: 'prod_web',
    subzones: {
      'static-site': { label: '营销静态 P1a', ids: [
        'site-content-editor',
        'daily-orchestrator',
      ] },
      'market-spa': { label: '市场 SPA P1b', ids: [
        'top-architect',
      ] },
      'workbench': { label: '工作台 P1c', ids: [
        'intake-dispatcher',
        'daily-orchestrator',
        'top-architect',
      ] },
      'modstore-api': { label: 'MODstore 后端 P1d', ids: [
        'top-architect',
        'employee-interview-assistant',
      ] },
      'docs-seo': { label: '文档 SEO P1e', ids: [
        'doc-knowledge-curator',
        'site-content-editor',
      ] },
      'nginx-deploy': { label: 'nginx 部署 P1f', ids: [
        'daily-orchestrator',
        'deploy-release-officer',
      ] },
    },
  },
  prod_mod: {
    label: '智能应用研发部',
    five_line_id: 'prod_mod',
    subzones: {
      'craft-pipeline': { label: 'Craft 13 步 P2', ids: [
        'intake-dispatcher',
        'top-architect',
        'test-qa-runner',
        'deploy-release-officer',
        'daily-orchestrator',
      ] },
      'sandbox-catalog': { label: '沙盒 catalog P3', ids: [
        'test-qa-runner',
        'top-architect',
        'doc-knowledge-curator',
      ] },
      'mod-ota': { label: 'Mod OTA P6', ids: [
        'deploy-release-officer',
      ] },
      'roster-quality': { label: '编制质检', ids: [
        'employee-interview-assistant',
      ] },
    },
  },
  prod_software: {
    label: '软件研发部',
    five_line_id: 'prod_software',
    subzones: {
      'core-coding': { label: '核心编码 P2', ids: [
        'top-architect',
      ] },
      'testing': { label: '自动测试 P3', ids: [
        'test-qa-runner',
        'top-architect',
      ] },
      'build-release': { label: '构建发布 P4-P5', ids: [
        'deploy-release-officer',
        'test-qa-runner',
      ] },
      'ota-monitor': { label: 'OTA 监控 P6-P7', ids: [
        'deploy-release-officer',
        'daily-orchestrator',
      ] },
      'orchestration': { label: '编排迭代 P9-P10', ids: [
        'daily-orchestrator',
        'intake-dispatcher',
        'test-qa-runner',
      ] },
    },
  },
  shared_retention: {
    label: '安全治理部',
    five_line_id: 'shared_retention',
    subzones: {
      'ttl-janitor': { label: 'TTL 清理 R1', ids: [
        'doc-knowledge-curator',
      ] },
      'commit-guards': { label: '提交门禁 R2', ids: [
        'security-secrets-guard',
      ] },
      'legacy-archive': { label: 'legacy 归档 R3', ids: [
        'doc-knowledge-curator',
      ] },
      'alert-cve': { label: '告警 CVE R4', ids: [
        'daily-orchestrator',
        'security-secrets-guard',
      ] },
    },
  },
}

export const DEPARTMENT_ORDER = [
  'ops_acquisition',
  'ops_partner',
  'prod_web',
  'prod_mod',
  'prod_software',
  'shared_retention',
] as const

export const DEPARTMENT_COLORS: Record<string, string> = {
  ops_acquisition: '#22d3ee',
  ops_partner: '#4ade80',
  prod_web: '#fb923c',
  prod_mod: '#a78bfa',
  prod_software: '#facc15',
  shared_retention: '#79c0ff',
}

export const CRAFT_SUBZONE_ID = 'craft-pipeline'
