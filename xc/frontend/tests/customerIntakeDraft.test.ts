import { computed, reactive, ref } from 'vue'
import { expect, it, vi } from 'vitest'

import { post } from '@/api'
import { useIntakeDemand } from '../../mods/bridge/xcagi-customer-service-bridge/frontend/composables/useIntakeDemand'
import { createWorkbenchContext } from '../../mods/bridge/xcagi-customer-service-bridge/frontend/composables/workbenchContext'
import type { CustomerPipelineState } from '../../mods/bridge/xcagi-customer-service-bridge/frontend/composables/useCustomerWorkbench'

vi.mock('@/api', () => ({ get: vi.fn(), post: vi.fn() }))

it.each([
  ['connected', false],
  ['intake_done', true],
] as const)('keeps the %s customer delivery record while showing a draft', async (stage, sent) => {
  const pipeline = reactive({ stage, intake_sent: sent, username: 'fixture' })
  const ctx = createWorkbenchContext({
    selectedUserId: ref(11),
    selectedEnterpriseUser: computed(() => null),
    customerPipeline: pipeline as CustomerPipelineState,
    currentStageId: computed(() => pipeline.stage),
    pipelineStages: ref([]),
    clientSummaries: {},
    loadChangeRequestsForCustomer: vi.fn(),
    loadEnterpriseUsers: vi.fn(),
    loadFinanceLedger: vi.fn(),
    syncEnterpriseCredsFromPipeline: vi.fn(),
  })
  ctx.demandIntake.brief = 'prepare an intake form'
  const before = { ...pipeline }
  const atReload: Array<typeof before> = []
  ctx.loadPipelineForCustomer = async () => { atReload.push({ ...pipeline }) }
  ctx.syncSummaryFromPipeline = vi.fn()
  vi.mocked(post).mockResolvedValue({
    success: true,
    data: { ok: true, status: 'drafted', side_effects: [], items: [
      { message_text: 'draft for review', form_url: '/forms/draft' },
    ] },
  })
  await useIntakeDemand(ctx).generateDemandIntake()
  expect(ctx.demandIntake.messageText).toBe('draft for review')
  expect(ctx.demandIntake.signedFormUrl).toBe('/forms/draft')
  expect(atReload).toEqual([before])
  expect(pipeline).toEqual(before)
})
