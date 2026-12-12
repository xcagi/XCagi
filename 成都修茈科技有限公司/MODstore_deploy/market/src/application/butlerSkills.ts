import { ref } from 'vue'
import type { ESkillDef, SkillResult } from '../types/agent'

export const skillRevision = ref(0)

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

export function skillList(data: unknown): ESkillDef[] {
  const rows: unknown = record(data) ? data.items : data
  if (
    !Array.isArray(rows) ||
    !rows.every(
      (row) =>
        record(row) &&
        positive(row.id) &&
        typeof row.skill_id === 'string' &&
        row.skill_id.trim() &&
        typeof row.name === 'string' &&
        typeof row.is_active === 'boolean' &&
        (row.can_execute === undefined || typeof row.can_execute === 'boolean') &&
        (row.kind === undefined || row.kind === 'butler') &&
        [row.trigger_keywords, row.trigger_intent].every(
          (list) => list === undefined || (Array.isArray(list) && list.every((item) => typeof item === 'string')),
        ),
    )
  )
    throw new Error('技能列表格式异常，请刷新')
  return rows
}

export function checkToggle(data: unknown, id: number, active: boolean) {
  if (!record(data) || data.ok !== true || data.id !== id || data.is_active !== active) {
    throw new Error('技能状态未确认，请刷新核对')
  }
}

export function skillResult(data: unknown, id: number): SkillResult {
  const unknown = { success: false, message: '未收到有效技能回执，请核对运行记录' }
  if (!record(data)) return unknown
  if (!('run_id' in data || 'stage' in data || 'eskill_id' in data)) {
    const text = data.result || data.message
    if (data.success === true && !data.error && typeof text === 'string' && text.trim()) {
      return { success: true, message: text, assistantReply: text }
    }
    return unknown
  }
  if (!positive(data.run_id) || data.eskill_id !== id) return unknown
  if (
    data.error ||
    data.success === false ||
    typeof data.stage !== 'string' ||
    !['static', 'dynamic', 'solidified'].includes(data.stage) ||
    !record(data.output)
  ) {
    return { success: false, message: `技能运行 #${data.run_id} 未通过，请查看运行记录` }
  }
  const out = data.output
  const text = [out.eskill_result, out.result, out.message].find((value): value is string => typeof value === 'string' && !!value.trim())
  return { success: true, message: text || `技能运行 #${data.run_id} 已完成`, assistantReply: text }
}
