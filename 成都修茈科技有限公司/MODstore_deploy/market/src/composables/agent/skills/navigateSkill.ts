import { navigateAgentPage } from '../agentNavigation'
import type { AgentSkill } from '../../../types/agent'
import { ROUTE_NAME_MAP } from '../../../utils/agent/agentActionTypes'

function navigationTarget(message: string): string | undefined {
  const target = message.trim().toLowerCase()
    .replace(/^(?:请|麻烦)?(?:帮我|给我|我要|我想)?\s*/, '')
    .replace(/[。！!]+$/, '')
    .replace(/^(?:跳转到?|导航到?|打开|进入|去|到|go to |open |navigate to )\s*/, '')
    .trim()
  const key = Object.keys(ROUTE_NAME_MAP).find(alias =>
    [target, target.replace(/(?:页面|页)$/, '')].includes(alias.toLowerCase()),
  )
  return key ? ROUTE_NAME_MAP[key] : undefined
}

export function createNavigateSkill(router: ReturnType<typeof import('vue-router').useRouter>): AgentSkill {
  return {
    id: 'builtin:navigate',
    name: '页面导航',
    description: '帮助用户跳转到指定页面',
    version: '1.0.0',
    trigger: {
      matchesCommand: command => /^(?:跳转|导航|打开|进入|去|到|go to |open |navigate to )/.test(command) && !!navigationTarget(command),
    },
    permission: 'execute',
    metadata: { author: 'system', created_at: Date.now(), evolution_count: 0, usage_count: 0 },
    async execute(context) {
      const targetRouteName = navigationTarget(context.userMessage)
      if (!targetRouteName) {
        return {
          success: false,
          message: '未能识别目标页面，请说出具体页面名（例如：去会员页、打开钱包）。',
        }
      }

      try {
        await navigateAgentPage(router, { name: targetRouteName }, context.signal)
        return {
          success: true,
          message: `已跳转到 ${targetRouteName}`,
          assistantReply: `好的，已为您跳转到目标页面。`,
        }
      } catch (e: unknown) {
        return {
          success: false,
          message: `导航失败：${e instanceof Error ? e.message : String(e)}`,
        }
      }
    },
  }
}
