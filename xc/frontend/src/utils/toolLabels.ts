/**
 * 工具/动作的人类可读标签。
 *
 * 与 AgentRunTrace 共用，避免两套渲染各写一份映射后逐渐漂移。
 */
import { isAdminConsoleSpa } from '@/utils/adminConsoleUrl'

/** P004/P005: shared implementation, deployment-specific assistant identity. */
export function executionActorLabel(text: string, admin = isAdminConsoleSpa()): string {
  return text.replace(/^小[CX](?=正在|等待)/, admin ? '小X' : '小C')
}

const HOST_TOOL_LABELS = new Map<string, string>([
  ['execute_action', '执行任务'],
  ['execute_read', '读取业务数据'],
  ['assess_task', '评估任务'],
  ['capability_search', '查找可用能力'],
  ['capability_describe', '查看能力详情'],
  ['execute_employee', '安排员工执行'],
  ['execute_excel_read', '读取表格'],
  ['execute_excel_structure', '检查表格结构'],
  ['operations_health', '检查服务器、自治健康和待审变更'],
  ['execute_market_overview', '读取市场总览'],
  ['execute_delivery_overview', '读取客户交付统计'],
  ['task_evidence', '核验任务结果'],
  ['task_plan_read', '查看执行计划'],
  ['task_plan_revise', '调整执行计划'],
  ['task_recovery_context', '恢复任务上下文'],
  ['evaluate_task_plans', '评估执行方案'],
  ['propose_task_strategies', '制定执行方案'],
  ['revise_task_plan', '调整执行计划'],
  ['request_input', '请求补充信息'],
])

function labelKey(value: unknown): string {
  return String(value ?? '').trim().toLowerCase().replace(/[\s-]+/g, '_').split(/__|[.:/]/).at(-1) || ''
}

const HAS_CHINESE = /[\u3400-\u9fff]/

const TOOL_LABELS: Array<[RegExp, string]> = [
  [/^market$/i, '平台管理'],
  [/elt|导入/i, '数据对接'],
  [/attachment/i, '附件'],
  [/memory/i, '记忆'],
  [/knowledge|rag/i, '知识库'],
  [/business[_-]?db|database|sql/i, '业务数据库'],
  [/browser|web/i, '浏览器'],
  [/search/i, '搜索'],
  [/shell|terminal|command|exec/i, '终端'],
  [/file|document|word|pdf/i, '文档'],
  [/excel|sheet/i, '表格'],
  [/mail|message|wechat|wecom/i, '消息'],
  [/approval|approve/i, '审批中心'],
  [/customer/i, '客户资料'],
  [/product|material|inventory/i, '业务资料'],
]

const ACTION_LABELS: Record<string, string> = {
  write: '写入',
  create: '创建',
  update: '更新',
  delete: '删除',
  query: '查询',
  list: '读取列表',
  search: '搜索',
  read: '读取',
  import: '导入',
  export: '导出',
  execute: '执行',
  preview: '预览',
  describe: '查看详情',
  validate: '校验',
  verify: '核验',
  recover: '恢复',
  structure: '检查结构',
  view: '查看',
  clear: '清理',
  retry: '重试',
  send: '发送',
  approve: '审批',
}

export function toolDisplayName(toolId: string): string {
  const raw = String(toolId || '').trim()
  const exact = HOST_TOOL_LABELS.get(labelKey(raw))
  if (exact) return exact
  const match = TOOL_LABELS.find(([pattern]) => pattern.test(raw))
  return match?.[1] || (HAS_CHINESE.test(raw) ? raw : '工具')
}

export function actionDisplayName(action: string): string {
  const raw = String(action || '').trim()
  const key = labelKey(raw)
  return HOST_TOOL_LABELS.get(key)
    || (Object.prototype.hasOwnProperty.call(ACTION_LABELS, key) ? ACTION_LABELS[key] : undefined)
    || (HAS_CHINESE.test(raw) ? raw : '执行')
}

/** 展示层仅翻译执行事件，不改变原始工具名、状态、回执或业务内容。 */
export function executionProgressDisplayText(raw: unknown, fallback = '执行记录'): string {
  const value = String(raw ?? '').trim()
  const key = labelKey(value)
  const exact = HOST_TOOL_LABELS.get(key)
  if (exact) return exact
  const text = value.replace(/(?:[\w.-]+__)*\bexecute[ _-]+action\b/gi, '执行任务')
  return executionActorLabel(HAS_CHINESE.test(text) ? text : fallback)
}

function activityKey(raw: unknown): string {
  return labelKey(String(raw ?? '').trim().replace(/[.…]+$/, ''))
}

export function isToolActivityLabel(raw: unknown): boolean {
  const key = activityKey(raw)
  return key === 'tool_call' || HOST_TOOL_LABELS.has(key)
}

export function executionActivityLabel(raw: unknown, fallback = '小C正在执行…'): string {
  return executionActorLabel(rawExecutionActivityLabel(raw, fallback))
}

function rawExecutionActivityLabel(raw: unknown, fallback: string): string {
  const value = String(raw ?? '').trim()
  const key = activityKey(value)
  const active = new Map<string, string>([
    ['execute_action', '小C正在执行…'],
    ['running', '小C正在执行…'],
    ['executing', '小C正在执行…'],
    ['thinking', '小C正在思考…'],
    ['planning', '小C正在制定计划…'],
    ['searching', '小C正在查找资料…'],
    ['verifying', '小C正在核验结果…'],
    ['recovering', '小C正在恢复任务…'],
    ['waiting_approval', '小C正在等待您的确认'],
    ['tool_call', '小C正在使用工具…'],
    ['queued', '小C正在等待执行…'],
  ]).get(key)
  if (active) return active
  const tool = HOST_TOOL_LABELS.get(key)
  if (tool) return `小C正在${tool}…`
  const text = executionProgressDisplayText(value, '')
  if (!text) return fallback
  if (/^模型正在/.test(text)) return text.replace(/^模型/, '小C')
  if (/^正在/.test(text)) return `小C${text}`
  return text
}

export function executionToolTitle(toolId: string, action: string, state: string, fallback: string): string {
  if (![toolId, action].some(value => labelKey(value) === 'execute_action')) return fallback
  if (state === 'running') return executionActorLabel('小C正在执行…')
  if (state === 'waiting') return executionActorLabel('小C正在等待确认')
  if (state === 'unknown') return executionActorLabel('小C等待结果核对')
  return '执行任务'
}

export function toolIconClass(toolId: string, action = ''): string {
  // A generic host dispatch is not a terminal command. Keep its existing
  // status icon separate from the business tool/category icon.
  if ([toolId, action].some(value => labelKey(value) === 'execute_read')) return 'fa-database'
  if ([toolId, action].some(value => labelKey(value) === 'execute_action')) return 'fa-wrench'
  const raw = `${toolId} ${action}`
  if (/business[_-]?db|database|sql|customer|product|material|inventory/i.test(raw)) return 'fa-database'
  if (/browser|web/i.test(raw)) return 'fa-globe'
  if (/search|query|find/i.test(raw)) return 'fa-search'
  if (/shell|terminal|command|exec|code/i.test(raw)) return 'fa-terminal'
  if (/excel|sheet|table/i.test(raw)) return 'fa-table'
  if (/file|document|word|pdf/i.test(raw)) return 'fa-file-text-o'
  if (/mail|message|wechat|wecom|send/i.test(raw)) return 'fa-envelope-o'
  if (/approval|approve/i.test(raw)) return 'fa-check-square-o'
  if (/upload|import/i.test(raw)) return 'fa-upload'
  return 'fa-wrench'
}
