import { ref } from 'vue';

export type MarketMembershipPlan = {
  id: string;
  tier: string;
  title: string;
  price: string;
  description: string;
  features: string[];
};

function marketPlan(value: unknown): MarketMembershipPlan[] {
  if (!value || typeof value !== 'object') return [];
  const plan = value as Record<string, unknown>;
  const id = typeof plan.id === 'string' ? plan.id.trim()
    : typeof plan.id === 'number' && Number.isSafeInteger(plan.id) && plan.id > 0 ? String(plan.id) : '';
  const title = typeof plan.name === 'string' && plan.name.trim() ? plan.name : plan.title;
  const price = typeof plan.price === 'number' || typeof plan.price === 'string'
    ? String(plan.price).trim() : '';
  if (!id || typeof title !== 'string' || !title.trim() || !/^\d+(?:\.\d+)?$/.test(price)) return [];
  return [{
    id,
    tier: typeof plan.tier === 'string' ? plan.tier : '',
    title: title.trim(),
    price,
    description: typeof plan.description === 'string' ? plan.description : '',
    features: Array.isArray(plan.features) ? plan.features.filter((f): f is string => typeof f === 'string') : [],
  }];
}

export function useMpMembershipPlans() {
  const membershipPlans = ref<MarketMembershipPlan[]>([]);
  const loadingMembershipPlans = ref(false);
  let revision = 0;

  async function loadMembershipPlans(): Promise<void> {
    const request = ++revision;
    membershipPlans.value = [];
    loadingMembershipPlans.value = true;
    try {
      const response = await fetch('/api/market/membership-plans', {
        credentials: 'include',
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      });
      if (!response.ok) return;
      const body = await response.json();
      if (request === revision && body?.success === true && Array.isArray(body.data?.plans)) {
        membershipPlans.value = body.data.plans.flatMap(marketPlan);
      }
    } catch {
      // The public catalog may be offline. Only current market offers may be displayed.
    } finally {
      if (request === revision) loadingMembershipPlans.value = false;
    }
  }

  return { membershipPlans, loadingMembershipPlans, loadMembershipPlans };
}
