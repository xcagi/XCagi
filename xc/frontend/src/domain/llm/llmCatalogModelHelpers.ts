/**
 * 桌面端权威模型目录展示规则：按 category 分组、展示 capability 标签。
 * 市场与工作台共用，不决定服务端模型准入或计费。
 */

export const LLM_CATEGORY_ORDER = ['llm', 'vlm', 'image', 'video', 'other'] as const

export type LlmModelRow = {
  id: string
  category?: string
  capability?: Record<string, unknown>
}

export type LlmProviderBlock = {
  provider: string
  label?: string
  models?: string[]
  models_detailed?: LlmModelRow[]
}

export function categoryLabel(catalog: { category_labels?: Record<string, string> } | null | undefined, cat: string): string {
  return catalog?.category_labels?.[cat] || cat
}

export function modelOptionLabel(row: LlmModelRow): string {
  const id = row.id || ''
  const c = row.capability
  if (!c || typeof c !== 'object') return id
  const tags: string[] = []
  if (c.l3_status === 'approved') tags.push('L3已通过')
  else if (c.l3_status === 'pending') tags.push('L3审核中')
  if (c.l1_status === 'ok') tags.push('L1探针通过')
  else if (c.l1_status === 'pending') tags.push('L1待探针')
  if (c.platform_billing_ok === false) tags.push('平台计费受限')
  return tags.length ? `${id}（${tags.join('·')}）` : id
}

export function modelsForCategory<T extends { category?: string }>(
  block: { provider?: string; models?: string[]; models_detailed?: T[] } | null | undefined,
  cat: string,
): (T | { id: string; category: 'llm' })[] {
  if (!block) return []
  const detailed = block.models_detailed
  if (detailed && detailed.length) {
    return detailed.filter((r) => r.category === cat)
  }
  if (cat === 'llm' && block.models?.length) {
    return block.models.map((id) => ({ id, category: 'llm' as const }))
  }
  return []
}

/** Shared UI preference reconciliation only. Server-side admission remains authoritative. */
export function resolveCatalogPreference(catalog: {
  providers?: Array<{ provider?: string; models?: string[] }>
  preferences?: { provider?: string; model?: string }
}): { provider: string; model: string } {
  const providers = catalog.providers || []
  const pref = catalog.preferences || {}
  let provider = pref.provider || 'openai'
  if (!providers.some((row) => row.provider === provider)) {
    provider = providers[0]?.provider || 'openai'
  }
  const models = providers.find((row) => row.provider === provider)?.models || []
  const model = pref.model && models.includes(pref.model) ? pref.model : (models[0] || '')
  return { provider, model }
}
