import { describe, expect, it } from 'vitest'
import { buildProviderStatusMap, providerRowHasUsableKey } from './providerCredential'
import { buildProviderStatusMap as desktopMap, providerRowHasUsableKey as desktopUsable } from '../../../../../../xc/frontend/src/domain/llm/providerCredential'
import { categoryLabel, modelOptionLabel, modelsForCategory } from '../../composables/llmCatalogModelHelpers'
import * as desktopCatalog from '../../../../../../xc/frontend/src/domain/llm/llmCatalogModelHelpers'
import { formatPricingDetail } from '../../composables/useLlmPricingDisplay'
import { formatPricingDetail as desktopPricing } from '../../../../../../xc/frontend/src/domain/llm/llmPricingDisplay'
import { resolveMediaProviderModel } from '../../llmMedia'
import { resolveMediaProviderModel as desktopMedia } from '../../../../../../xc/frontend/src/domain/llm/llmMedia'
import { LLM_CATEGORY_ORDER } from '../../views/wallet/walletTypes'
import { resolveCatalogPreference } from '../../composables/llmCatalogModelHelpers'
import { llmUiMeta } from '../../llmModels'
import { llmUiMeta as desktopUiMeta } from '../../../../../../xc/frontend/src/domain/llm/llmModels'
import { classifyLlmCatalogIssue } from '../../llmProviderHealth'
import { classifyLlmCatalogIssue as desktopHealth } from '../../../../../../xc/frontend/src/domain/llm/llmProviderHealth'
import { resolveDefaultEmployeeLlmFromStatusAndCatalog } from './defaultEmployeeLlm'
import { resolveDefaultEmployeeLlmFromStatusAndCatalog as desktopEmployeeDefault } from '../../../../../../xc/frontend/src/domain/llm/defaultEmployeeLlm'

describe('desktop-owned model rules', () => {
  it('uses the desktop credential and status rules rather than a second implementation', () => {
    expect(buildProviderStatusMap).toBe(desktopMap)
    expect(providerRowHasUsableKey).toBe(desktopUsable)
    const byok = { provider: 'example', has_user_override: true }
    expect(providerRowHasUsableKey(byok, false)).toBe(false)
    expect(providerRowHasUsableKey(byok, true)).toBe(true)
    expect(providerRowHasUsableKey({ provider: 'example', has_platform_key: true }, false)).toBe(true)
  })
  it('uses the same category, capability and model-list presentation', () => {
    expect(categoryLabel).toBe(desktopCatalog.categoryLabel)
    expect(modelOptionLabel).toBe(desktopCatalog.modelOptionLabel)
    expect(modelsForCategory).toBe(desktopCatalog.modelsForCategory)
    expect(LLM_CATEGORY_ORDER).toBe(desktopCatalog.LLM_CATEGORY_ORDER)
    expect(formatPricingDetail).toBe(desktopPricing)
    expect(resolveMediaProviderModel).toBe(desktopMedia)
    expect(llmUiMeta).toBe(desktopUiMeta)
    expect(classifyLlmCatalogIssue).toBe(desktopHealth)
    expect(resolveDefaultEmployeeLlmFromStatusAndCatalog).toBe(desktopEmployeeDefault)
    expect(resolveCatalogPreference).toBe(desktopCatalog.resolveCatalogPreference)
    expect(resolveCatalogPreference({ providers: [{ provider: 'available', models: ['model-a'] }], preferences: { provider: 'retired', model: 'old' } })).toEqual({ provider: 'available', model: 'model-a' })
    const row = { id: 'example', category: 'llm', pricing: { effective_input_per_1k: 1 } }
    expect(modelsForCategory({ provider: 'example', models_detailed: [row] }, 'llm')).toEqual([row])
    expect(modelOptionLabel({ id: 'example', capability: { platform_billing_ok: false } })).toContain('平台计费受限')
  })
})
