import { normalizeAgentCommand } from '../../../utils/agent/agentSkillRegistry'
import { navigateAgentPage } from '../agentNavigation'
import type { AgentSkill } from '../../../types/agent'

const employeeCommand = /^(?:(?:搜索|查找|查询|推荐|找)(?:一个|一名)?([^，。！？?,!\s]{0,18})员工|员工市场|(?:搜索|查找|查询|推荐)员工[：: ](.+))$/

export function createSearchEmployeeSkill(router: ReturnType<typeof import('vue-router').useRouter>): AgentSkill {
  return {
    id: 'builtin:search_employee',
    name: '搜索 AI 员工',
    description: '在 AI 市场中搜索并推荐合适的员工',
    version: '1.0.0',
    trigger: {
      matchesCommand: command => employeeCommand.test(command),
    },
    permission: 'execute',
    metadata: { author: 'system', created_at: Date.now(), evolution_count: 0, usage_count: 0 },
    async execute(context, args) {
      const match = employeeCommand.exec(normalizeAgentCommand(context.userMessage))
      const q = typeof args?.query === 'string' ? args.query.trim() : (match?.[1] ?? match?.[2] ?? '').trim()
      try {
        await navigateAgentPage(router, { name: 'ai-store', query: q ? { nav: 'all', q } : { nav: 'all' } }, context.signal)
        return {
          success: true,
          message: q ? `已打开全部员工目录，搜索词为「${q}」。` : '已打开全部员工目录。',
        }
      } catch (e: unknown) {
        return {
          success: false,
          message: `跳转失败：${e instanceof Error ? e.message : String(e)}`,
        }
      }
    },
  }
}
