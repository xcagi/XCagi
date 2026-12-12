import type { AgentSkill } from '../../../types/agent'
import { serializeVisibleDom } from '../../../utils/agent/pageSerializer'

export const readPageSkill: AgentSkill = {
  id: 'builtin:read_page',
  name: '读取页面内容',
  description: '读取并总结当前页面的内容，帮助用户了解页面信息',
  version: '1.0.0',
  trigger: {
    matchesCommand: command => /^(?:这里有什么|(?:看看|读取|总结|介绍|查看)(?:一下)?(?:当前|这个|本)?页面(?:内容)?|(?:当前|这个|本)页面有什么(?:内容)?|read (?:this |the )?page)[?？]?$/.test(command),
  },
  permission: 'read',
  metadata: { author: 'system', created_at: Date.now(), evolution_count: 0, usage_count: 0 },
  async execute(_context) {
    const summary = serializeVisibleDom()
    const short = summary.slice(0, 600)
    return {
      success: true,
      message: short,
      assistantReply: `当前页面信息如下：\n${short}`,
    }
  },
}
