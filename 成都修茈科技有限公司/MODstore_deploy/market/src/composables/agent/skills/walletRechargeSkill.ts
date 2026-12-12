import { navigateAgentPage } from '../agentNavigation'
import type { AgentSkill } from '../../../types/agent'

export function createWalletRechargeSkill(router: ReturnType<typeof import('vue-router').useRouter>): AgentSkill {
  return {
    id: 'builtin:wallet_recharge',
    name: '钱包充值',
    description: '引导用户前往充值页面',
    version: '1.0.0',
    trigger: {
      matchesCommand: command => /^(?:钱包充值|充值|充钱|添加余额|加钱|recharge)$/.test(command),
    },
    permission: 'execute',
    metadata: { author: 'system', created_at: Date.now(), evolution_count: 0, usage_count: 0 },
    async execute(context, _args) {
      try {
        await navigateAgentPage(router, { name: 'recharge' }, context.signal)
        return {
          success: true,
          message: '已跳转到充值页面',
          assistantReply: '好的，已为您打开充值页面，请选择充值金额。',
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
