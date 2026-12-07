// CI SSOT: generated from xc/config/duty_roster.json + xc/{mods,mods_admin}/_employees/*/manifest.json — DO NOT EDIT BY HAND

import '../models/conversation.dart';

class DutyRosterEmployee {
  const DutyRosterEmployee({
    required this.id,
    required this.label,
    required this.summary,
  });

  final String id;
  final String label;
  final String summary;
}

const adminDutyModId = 'admin-duty-employees';
const plannedAdminEmployeeCount = 12;

const adminDutyRosterEmployees = <DutyRosterEmployee>[
  DutyRosterEmployee(
    id: 'user-customer-service-officer',
    label: '客户客服',
    summary: '查看并回复企业客户的客服消息',
  ),
  DutyRosterEmployee(
    id: 'site-content-editor',
    label: '静态站内容编辑员',
    summary: '维护 xiu-ci.com 营销静态页面的内容、文案、图片引用与数据 JSON；不涉及服务器配置或后端逻辑。',
  ),
  DutyRosterEmployee(
    id: 'daily-orchestrator',
    label: '每日编排员',
    summary: '每日编排员工包：direct-python 子能力只读排序工作项；真实派工、分支、提交与审批仍由宿主受控链执行。',
  ),
  DutyRosterEmployee(
    id: 'deploy-release-officer',
    label: '发布部署主管',
    summary: '编排 xiu-ci.com 全站的构建与发布流程，包含 Docker 镜像、腾讯云 Pages 部署、脚本维护；不写业务逻辑。',
  ),
  DutyRosterEmployee(
    id: 'security-secrets-guard',
    label: '安全密钥守卫',
    summary:
        '保护 xiu-ci.com 所有密钥、证书与敏感配置；进行依赖 CVE 扫描、CSP/Headers 审计；发现问题时告警，不自动修改生产配置。',
  ),
  DutyRosterEmployee(
    id: 'doc-knowledge-curator',
    label: '文档知识管理员',
    summary:
        '维护 xiu-ci.com 与 MODstore 平台的全部文档资产：README、ESkill.md、docs/ 目录、需求/方案 Markdown，以及 yuangon/ 各员工 README 同步；可调用 py-doc-generator.xcemp 与 project-doc-generator.xcemp 辅助生成文档；不修改源码。员工包专属文档（fhd-employee-composition.md、员工制作增强设计方案.md、employee_publish_wizard.md、0003-artifacts-bundles-employee-packs.md）由 employee-pack-curator 全权负责，本员工不主动修改。',
  ),
  DutyRosterEmployee(
    id: 'top-architect',
    label: '顶级架构师员工',
    summary:
        '掌握 XCMAX/xc/MODstore/移动端/员工体系的全局架构地图，负责架构答疑、学习辅导、升级路线、ADR、跨端影响评审与风险拆解；默认只读分析，变更需派发给对应岗位执行。',
  ),
  DutyRosterEmployee(
    id: 'employee-interview-assistant',
    label: '员工信息访谈员',
    summary:
        '面向内部编制与协作场景：通过结构化提问与表单补全，帮助其他员工（及岗位包）补全元数据、能力说明、\n运行依赖与风险字段；不替代 HR 正式录用流程，不存储敏感个人身份信息于未授权位置。',
  ),
  DutyRosterEmployee(
    id: 'payment-billing-reconciler',
    label: '支付账单对账员',
    summary: '维护 MODstore 支付与账单模块：支付宝接口、订单管理、LLM 计费与订阅续费；对账只读为主，禁止直接写生产 DB。',
  ),
  DutyRosterEmployee(
    id: 'intake-dispatcher',
    label: '需求接入员',
    summary:
        '把外部输入（admin 自然语言下达、邮件、微信、客服工单、`mianshi/` 候补包、外部 webhook）规整成结构化 task，写入「待派发」队列；本岗只做语义解析与归一化，不直接选员工、不直接改业务代码。',
  ),
  DutyRosterEmployee(
    id: 'test-qa-runner',
    label: '测试质量运行员',
    summary:
        '负责全站测试套件的维护与执行：pytest 单元/集成测试、vitest 前端单测、Playwright E2E 测试、pre-commit hooks、覆盖率门禁、CI 工作流测试步骤、TypeScript 类型检查；输出测试结果并推动覆盖率达标；不修改被测源码。',
  ),
  DutyRosterEmployee(
    id: 'ecosystem-partner-onboard-officer',
    label: '生态伙伴接入员',
    summary: 'O-B B1 生态伙伴 onboarding · 租户隔离 · 联合 SSO 与伙伴档案建档。',
  ),
];

List<ConversationItem> adminDutyRosterConversationItems() {
  return adminDutyRosterEmployees.map((employee) {
    return ConversationItem(
      id: 'employee:$adminDutyModId:${employee.id}',
      type: ConversationType.aiTask,
      title: employee.label,
      subtitle: employee.summary,
      timestampText: '',
    );
  }).toList(growable: false);
}
