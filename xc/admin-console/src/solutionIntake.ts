import api from '@host/api/core'
import { captureAuthSession, hasKnownEnterpriseSession } from '@host/utils/authSessionCache'

type Row = { audit_code: string; stage: string; public_contact?: boolean }

export async function receivePage(before = 0) {
  const current = captureAuthSession()
  const page = await api.get<{ items: Row[]; next: number }>(
    '/api/xcmax/market-proxy/enterprise-solutions/queue/' + before,
  )
  for (const row of page.items) {
    if (!current()) return 0
    if (!['received', 'assigned'].includes(row.stage) || !/^XC-[0-9]+$/.test(row.audit_code)) continue
    const id = Number(row.audit_code.slice(3))
    if (!Number.isSafeInteger(id) || id < 1) continue
    try {
      const suffix = row.public_contact === true ? '&public_contact=true' : ''
      await api.post('/api/xcmax/local/solution-receptions/' + id + '/advance?auto_intake=true' + suffix, null)
    } catch (error) {
      if (!current()) return 0
      console.warn('[admin] 官网需求待重试', id, (error as { status?: number })?.status)
    }
  }
  return current() && Number.isSafeInteger(page.next) && page.next > 0 && (!before || page.next < before)
    ? page.next : 0
}

export async function startIntake(before = 0) {
  const current = captureAuthSession()
  let next = 0
  try {
    if (hasKnownEnterpriseSession()) next = await receivePage(before)
  } catch {
    console.warn('[admin] 暂时无法读取官网需求队列')
  } finally {
    window.setTimeout(() => void startIntake(current() ? next : 0), next ? 3000 : 30000)
  }
}
