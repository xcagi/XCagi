import type { Router } from 'vue-router'
import { waitForReceipt } from '../../application/workbenchReceipt'

export async function navigateAgentPage(
  router: Router,
  target: { name: string; query?: Record<string, string> },
  signal?: AbortSignal,
) {
  const failure = await waitForReceipt(30_000, () => router.push(target), signal)
  // A cancelled guard can resolve with a failure instead of rejecting. A
  // redirect can also resolve normally on a different page.
  const current = router.currentRoute?.value
  if (failure || (current && current.name !== target.name)) {
    throw new Error('未确认到达目标页面，请核对当前页面。')
  }
}
