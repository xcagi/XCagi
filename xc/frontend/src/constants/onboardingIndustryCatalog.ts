import industryDocument from '../../../config/industry_presets.json'

export type OnboardingIndustryCategoryId =
  | 'manufacturing'
  | 'commerce'
  | 'construction'
  | 'technology'
  | 'business-services'
  | 'consumer-services'
  | 'health-education'
  | 'agriculture-energy'
  | 'public-organizations'

export type OnboardingIndustryCategory = {
  id: OnboardingIndustryCategoryId
  label: string
  icon: string
}

export type OnboardingIndustryOption = {
  id: string
  name: string
  scenario: string
  categoryId: OnboardingIndustryCategoryId
  aliases: string[]
  popular?: boolean
}

// The same configuration is read by the backend, including the mobile API.
// The runtime vocabulary in preset_ids is deliberately separate from company choices.
export const ONBOARDING_INDUSTRY_CATEGORIES: readonly OnboardingIndustryCategory[] =
  industryDocument.company_industry_catalog.categories as OnboardingIndustryCategory[]

export const ONBOARDING_INDUSTRY_OPTIONS: readonly OnboardingIndustryOption[] =
  industryDocument.company_industry_catalog.options as OnboardingIndustryOption[]

/** System capabilities and platform roles are not enterprise industry choices. */
export function isCompanyIndustryChoice(id: string): boolean {
  const value = id.trim()
  return value.length > 0 && value.length <= 32 && !['考勤', 'attendance-industry', '管理端'].includes(value)
}

export function listOnboardingIndustryOptions(): OnboardingIndustryOption[] {
  return ONBOARDING_INDUSTRY_OPTIONS.map((item) => ({ ...item, aliases: [...item.aliases] }))
}
