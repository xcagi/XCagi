import { afterEach, describe, expect, it, vi } from 'vitest'
import { useMpMembershipPlans } from '../../../mods/bridge/xcagi-model-payment-bridge/frontend/views/model-payment/useMpMembershipPlans'

afterEach(() => { vi.unstubAllGlobals() })

const offer = { id: 'market-plan', tier: 'legacy-tier', name: '市场套餐', price: '12.00', features: ['模型服务'] }
const catalog = (plans: unknown[]) => Response.json({ success: true, data: { plans } })

describe('market membership catalog', () => {
  it('only shows identifiable, priced offers returned by the market', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(catalog([
      null, {}, { ...offer, id: '' }, { ...offer, price: -1 }, offer, { ...offer, id: 49, price: 0 },
    ])))
    const plans = useMpMembershipPlans()
    expect(plans.membershipPlans.value).toEqual([])
    await plans.loadMembershipPlans()
    expect(plans.membershipPlans.value).toEqual([
      { id: offer.id, tier: offer.tier, title: offer.name, price: offer.price, description: '', features: offer.features },
      { id: '49', tier: offer.tier, title: offer.name, price: '0', description: '', features: offer.features },
    ])
  })

  it.each([
    () => Promise.reject(new Error('offline')),
    () => Promise.resolve(new Response(null, { status: 503 })),
    () => Promise.resolve(Response.json({ success: false, data: { plans: [offer] } })),
    () => Promise.resolve(catalog([])),
  ])('clears a prior offer when a fresh catalog is unavailable', async (failure) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(catalog([offer])).mockImplementationOnce(failure))
    const plans = useMpMembershipPlans()
    await plans.loadMembershipPlans()
    expect(plans.membershipPlans.value).toHaveLength(1)
    await plans.loadMembershipPlans()
    expect(plans.membershipPlans.value).toEqual([])
    expect(plans.loadingMembershipPlans.value).toBe(false)
  })

  it('ignores an earlier request that completes after a retry', async () => {
    let finish!: (value: Response) => void
    vi.stubGlobal('fetch', vi.fn()
      .mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve }))
      .mockResolvedValueOnce(catalog([])))
    const plans = useMpMembershipPlans()
    const earlier = plans.loadMembershipPlans()
    await plans.loadMembershipPlans()
    finish(catalog([offer]))
    await earlier
    expect(plans.membershipPlans.value).toEqual([])
  })
})
