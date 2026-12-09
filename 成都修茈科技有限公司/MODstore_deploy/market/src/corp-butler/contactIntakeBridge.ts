/** 联系页问卷 ↔ 官网管家桥接（依赖 contact-intake.js 挂载的 window.XcContactIntake） */

export type IntakeStepId = 'profile' | 'problem' | 'workflow' | 'contact' | 'plan' | 'review'

export type ContactIntakeState = {
  userRole: string
  industry: string
  roleSummary: string
  primaryGoal: string
  directions: string[]
  manualSteps: string
  painGoals: string
  sampleDesc: string
  name: string
  phone: string
  email: string
  company: string
  timeline: string
  budget: string
  needIntegration: string
  integrationNote: string
  extraNote: string
}

const advisorFactLabels = {
  userRole: '岗位角色', industry: '行业', roleSummary: '日常工作', primaryGoal: '最想改善',
  directions: '期望方向', manualSteps: '现有流程', painGoals: '痛点', sampleDesc: '样例说明',
  company: '公司', timeline: '上线时间', budget: '预算', needIntegration: '系统对接',
  integrationNote: '对接说明', desktopOs: '电脑系统', needMobile: '需要手机端',
} as const

type AdvisorManualFacts = Partial<Pick<ContactIntakeState, Exclude<keyof typeof advisorFactLabels, 'desktopOs' | 'needMobile'>>
  & { desktopOs: string; needMobile: boolean }>

export type AiAssistFillResult = { ok: boolean; message: string }

export type XcContactIntake = {
  getAdvisorManualFacts?: () => AdvisorManualFacts
  applyAdvisorSummary?: (summary: string, kind?: 'workflow') => boolean
  prefillAdvisorDraft?: (loadDraft: () => Promise<Partial<ContactIntakeState>>, initialDraft?: Partial<ContactIntakeState>) => Promise<void>
  prefillLiveAdvisorDraft?: (loadDraft: () => Promise<Partial<ContactIntakeState>>, initialDraft?: Partial<ContactIntakeState>) => Promise<void>
  getState: () => ContactIntakeState
  goToStep: (stepId: IntakeStepId | string) => void
  applyDraft: (partial: Partial<ContactIntakeState>) => void
  highlightField: (fieldId: string) => void
  validateCurrentStep: () => boolean
  buildMessage: () => string
  isSubmitted: () => boolean
  getCurrentStepId: () => string
  stepIds: () => string[]
  runAiAssistFill?: (opts: { company: string; system: string }) => Promise<AiAssistFillResult>
  selectAiCompany?: (item: { name: string; exact?: boolean }) => void
}

const STEP_ORDER: IntakeStepId[] = ['profile', 'problem', 'workflow', 'contact', 'plan', 'review']

declare global {
  interface Window {
    XcContactIntake?: XcContactIntake
  }
}

export function isContactPage(pathname = typeof window !== 'undefined' ? window.location.pathname : ''): boolean {
  return /\/contact(?:\.html)?\/?$/i.test(pathname)
}

export function getBridge(): XcContactIntake | null {
  if (typeof window === 'undefined') return null
  const b = window.XcContactIntake
  return b && typeof b.applyDraft === 'function' ? b : null
}

const profileRoleNames: Record<string, string> = {
  企业负责人: '企业负责人', 老板: '企业负责人', 合伙人: '企业负责人', 创始人: '企业负责人',
  店主: '企业负责人', 厂长: '企业负责人', 总经理: '企业负责人', 公司负责人: '企业负责人', 负责人: '企业负责人',
  业务或销售: '业务或销售', 业务员: '业务或销售', 销售: '业务或销售', 销售员: '业务或销售', 跟单员: '业务或销售',
  运营或行政: '运营或行政', 运营: '运营或行政', 行政: '运营或行政', 文员: '运营或行政',
  财务: '财务', 会计: '财务', 出纳: '财务',
  IT或技术: 'IT或技术', IT: 'IT或技术', 技术: 'IT或技术', 程序员: 'IT或技术', 信息化: 'IT或技术',
  其他: '其他', 其他岗位: '其他',
}

/** Immediate, conservative copies of customer-authored facts; uncertain text stays for model extraction. */
export function advisorProfileFromContext(context: string): Partial<ContactIntakeState> {
  if (!context || context.length > 24000) return {}
  const draft: Partial<ContactIntakeState> = {}
  const unknown = /^(?:无|未知|暂无|不详|未提供|不确定|待确认|待补充|未明确)$/
  const roleName = (text: string) => {
    let name = text.trim().replace(/^做/, '').replace(/的$/, '')
    if (!Object.prototype.hasOwnProperty.call(profileRoleNames, name)) name = name.replace(/^.{0,24}(?:公司|企业|工厂|店铺)的?/, '')
    return Object.prototype.hasOwnProperty.call(profileRoleNames, name) ? profileRoleNames[name] : undefined
  }
  const uncertain = /不确定|未知|没想好|不知道|尚未|还没|未定|待确认|待补充/
  const businessTask = /出货|发货|订单|库存|考勤|Excel|表格|对账|采购|报表|生产|单据|录入|回款|账务|开票|物流|工资|报销|客服/i
  const clip = (text: string, limit: number) => Array.from(text.trim()).slice(0, limit).join('')
  const work: string[] = []
  let workUncertain = false
  const workKey = (text: string) => text.replace(/^(?:我们|我)?(?:现在|目前)?(?:平时|日常|每天|每月|每周|月底)?(?:主要)?(?:在)?/, '').replace(/^是/, '').trim()
  const retractWork = (target: string) => {
    const key = workKey(target)
    if (!key) return false
    if (!work.length) {
      workUncertain = true
      return true
    }
    let matched = false
    for (let i = work.length - 1; i >= 0; i--) {
      const current = workKey(work[i])
      if (current === key) {
        work.splice(i, 1)
        matched = true
      } else if (current.includes(key)) {
        // A compound phrase cannot be safely split by substring deletion.
        workUncertain = true
        matched = true
      }
    }
    if (matched && !work.length && !workUncertain) draft.roleSummary = ''
    return matched
  }
  const sentences = context.split(/\n\s*\n/)
    .filter(turn => !/(?:示例|样例|模拟|扮演|举例|[“”「」『』"'`<>])/.test(turn))
    .flatMap(turn => turn.split(/[。；;\n]+/))
  for (const sentence of sentences) {
    // Do not reinterpret quoted, hypothetical or third-party examples as the visitor's profile.
    if (/(?:如果|假如|假设|比如|例如|举例|示例|样例|模拟|扮演|转述|引用|模板|[“”「」『』"'`<>])/.test(sentence)
      || /^(?:请|帮我(?:写|编|生成)|给我|他|她|客户|朋友|老板|同事|我有|我认识|我听说|我帮|我替|我代|(?:我的|我们的|我们)(?:客户|朋友|老板|员工|同事))/.test(sentence.trim())) continue
    let correctingCompany = false
    let correctingWork = false
    for (const raw of sentence.split(/[，,]+/)) {
      const part = raw.trim()
      if (!part || /[？?]/.test(part)) continue
      const denial = part.match(/^(?:我(?:目前|现在)?)?(?:不是|并非)(.+)$/)
      const deniedRole = denial && roleName(denial[1])
      if (deniedRole && (!draft.userRole || deniedRole === draft.userRole)) draft.userRole = ''
      if (denial && !deniedRole && draft.industry?.includes(denial[1])) {
        draft.industry = ''
        correctingCompany = true
      }
      if (denial && !deniedRole && work.join('，').includes(denial[1])) correctingWork = retractWork(denial[1]) || correctingWork
      const companyDenial = part.match(/^(?:我们(?:的)?(?:公司|企业|工厂|店铺)?|我的(?:公司|企业|工厂|店铺))(?:现在|目前)?(?:不再|不)(?:做|从事|经营|主营)(.+)$/)
      if (companyDenial && (!draft.industry || draft.industry.includes(companyDenial[1]))) {
        draft.industry = ''
        correctingCompany = true
      }
      const workDenial = part.match(/^(?:我|我们)(?:现在|目前|平时|每天)?(?:不再|不)(忙|负责|处理|整理|核对|统计|录入|制作)(.+)$/)
      if (workDenial) correctingWork = retractWork(workDenial[1] + workDenial[2]) || correctingWork
      const role = part.match(/^(?:(?:我的)?(?:身份|岗位角色|岗位|角色|职位)\s*[:：]\s*|我(?:目前|现在)?(?:是|做|从事)(?:一名|一个|一位)?)(.+)$/)
      if (role) {
        const mapped = roleName(role[1])
        if (mapped) draft.userRole = mapped
        else if (unknown.test(role[1].trim())) draft.userRole = ''
      }
      const companyLabel = part.match(/^(?:我们(?:的)?|我的)?(?:公司做什么|公司业务|主营业务|行业\/业务|行业)\s*[:：]\s*(.+)$/)
      const companyStatement = /^(?:我们(?:的)?(?:公司|企业|工厂|店铺)?|我的(?:公司|企业|工厂|店铺))(?:目前|现在)?(?:主要)?(?:是(?:一家)?做|做|从事|经营|主营)/.test(part)
      const company = companyLabel?.[1] ?? (companyStatement || (correctingCompany && /^是(?:做|从事|经营)/.test(part)) ? part : '')
      if (company) {
        draft.industry = unknown.test(company) || uncertain.test(company) || /(?:不是|并非|不再做|不做|不从事|不经营|不主营)/.test(company) ? '' : clip(company, 128)
        correctingCompany = false
      }
      const workLabel = part.match(/^(?:日常工作|日常在忙|平时主要忙什么|平时主要在忙什么|工作内容|业务需求)\s*[:：]\s*(.+)$/)
      const ownWork = /^(?:(?:我|我们)(?:现在|目前)?(?:平时|日常|每天|每月|每周)?(?:主要)?(?:在)?(?:忙|负责|处理|整理|核对|统计|录入|制作)|(?:我|我们)?(?:平时|日常|每天|月底|每月|每周))/.test(part)
      const need = /^(?:我|我们)(?:想|希望|需要)/.test(part) && businessTask.test(part)
      const continuation = work.length > 0 && /^(?:核对|整理|处理|统计|录入|制作|还要|以及)/.test(part) && businessTask.test(part)
      const value = workDenial ? '' : workLabel?.[1] ?? (ownWork || need || continuation || (correctingWork && /^是(?:忙|做|负责|处理|整理|核对|统计|录入|制作)/.test(part)) ? part : '')
      if (workLabel && (unknown.test(value) || uncertain.test(value))) {
        work.length = 0
        workUncertain = false
        draft.roleSummary = ''
      }
      if (value && !unknown.test(value) && !uncertain.test(value) && !/(?:购买|付款|买断|体验版|你好|不是|并非|不忙|不做|不负责|不用|不需要)/.test(value)) {
        if (!work.includes(value)) work.push(value)
        correctingWork = false
      }
    }
    const summary = work.join('，')
    if (workUncertain) delete draft.roleSummary
    else if (summary.length >= 4) draft.roleSummary = clip(summary, 2000)
    else if (summary.length) delete draft.roleSummary
  }
  return draft
}

export function advisorManualContext(): string {
  const facts = getBridge()?.getAdvisorManualFacts?.()
  if (!facts) return ''
  const lines = Object.entries(advisorFactLabels).flatMap(([key, label]) => {
    const value = facts[key as keyof AdvisorManualFacts]
    if (value === undefined) return []
    const answer = Array.isArray(value) ? value.join('、') : typeof value === 'boolean' ? (value ? '是' : '否') : value
    return [`${label}：${answer || '客户已清空，待确认'}`]
  })
  return lines.length ? ['【客户当前手填的业务问卷】', ...lines].join('\n') : ''
}

export function waitForBridge(timeoutMs = 4000): Promise<XcContactIntake | null> {
  const existing = getBridge()
  if (existing) return Promise.resolve(existing)
  if (typeof document === 'undefined') return Promise.resolve(null)

  return new Promise((resolve) => {
    const started = Date.now()
    const tick = () => {
      const b = getBridge()
      if (b) {
        resolve(b)
        return
      }
      if (Date.now() - started >= timeoutMs) {
        resolve(null)
        return
      }
      window.setTimeout(tick, 80)
    }
    tick()
  })
}

function stepIncomplete(stepId: IntakeStepId, s: ContactIntakeState): boolean {
  switch (stepId) {
    case 'profile':
      return !s.userRole.trim() || !s.roleSummary.trim()
    case 'problem':
      return !s.primaryGoal.trim()
    case 'workflow':
      return !s.manualSteps.trim() || !s.painGoals.trim()
    case 'contact':
      return !s.name.trim() || !s.email.trim()
    case 'plan':
      return !s.timeline.trim() || !s.needIntegration.trim()
    case 'review':
      return false
    default:
      return false
  }
}

export function inferEarliestIncompleteStep(state: ContactIntakeState): IntakeStepId {
  for (const id of STEP_ORDER) {
    if (stepIncomplete(id, state)) return id
  }
  return 'review'
}

export function scrollToIntake(): void {
  document.querySelector('.contact-intake-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

export function applyDraftSafe(draft: Partial<ContactIntakeState>): boolean {
  const bridge = getBridge()
  if (!bridge || bridge.isSubmitted()) return false
  bridge.applyDraft(draft)
  const merged = { ...bridge.getState(), ...draft }
  bridge.goToStep(inferEarliestIncompleteStep(merged))
  scrollToIntake()
  return true
}

/** 联系页：公司与系统类型 → 一键预填（供移动端 AI 管家调用） */
export async function runContactAiAssistFill(company: string, system: string): Promise<AiAssistFillResult> {
  const bridge = await waitForBridge(8000)
  if (!bridge) {
    scrollToIntake()
    return { ok: false, message: '问卷尚未就绪，请刷新页面后重试。' }
  }
  if (bridge.isSubmitted()) {
    return { ok: false, message: '您已提交过需求问卷，如需修改请通过电话或邮件联系我们。' }
  }
  if (typeof bridge.runAiAssistFill !== 'function') {
    scrollToIntake()
    return { ok: false, message: '预填功能未加载，请强制刷新页面（Cmd+Shift+R）后重试。' }
  }
  const c = company.trim()
  const s = system.trim()
  if (!c || !s) {
    return { ok: false, message: '请填写公司名称和系统 / 业务类型。' }
  }
  return bridge.runAiAssistFill({ company: c, system: s })
}

export function describeDraftFields(draft: Partial<ContactIntakeState>): string[] {
  const labels: Record<string, string> = {
    ...advisorFactLabels,
    name: '姓名',
    phone: '手机',
    email: '邮箱',
    extraNote: '补充说明',
  }
  const filled: string[] = []
  for (const [key, label] of Object.entries(labels)) {
    const val = draft[key as keyof ContactIntakeState]
    if (val == null) continue
    if (Array.isArray(val) && val.length) filled.push(label)
    else if (typeof val === 'string' && val.trim()) filled.push(label)
  }
  return filled
}
