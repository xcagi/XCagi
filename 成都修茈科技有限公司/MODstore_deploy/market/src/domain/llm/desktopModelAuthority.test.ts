import { describe, expect, it } from 'vitest'
import { buildProviderStatusMap, providerRowHasUsableKey } from './providerCredential'
import { buildProviderStatusMap as desktopMap, providerRowHasUsableKey as desktopUsable } from '../../../../../../xc/frontend/src/domain/llm/providerCredential'
import { categoryLabel, modelOptionLabel, modelsForCategory } from '../../composables/llmCatalogModelHelpers'
import * as desktopCatalog from '../../../../../../xc/frontend/src/domain/llm/llmCatalogModelHelpers'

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
    expect(modelOptionLabel({ id: 'example', capability: { platform_billing_ok: false } })).toContain('平台计费受限')
  })
})
