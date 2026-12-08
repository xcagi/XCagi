import { describe, expect, it } from 'vitest'
import { initialConsultationRole, officialSupportHref, supportLoginHref } from './consultationRole'

describe('single consultation entry', () => {
  it('defaults to XiaoX and accepts only the explicit XiaoC role', () => {
    expect(initialConsultationRole('')).toBe('x')
    expect(initialConsultationRole('?role=admin')).toBe('x')
    expect(initialConsultationRole('?role=c')).toBe('c')
  })

  it('preserves original business context but never forwards arbitrary credentials or redirect URLs', () => {
    const url = new URL(officialSupportHref({ order_no: '订单 A&B', ticket_id: '17', scene: 'refund', role: 'admin', access_token: 'secret', redirect: '//example.com' }), 'https://example.test')
    expect(url.pathname).toBe('/solutions.html')
    expect(url.searchParams.get('role')).toBe('c')
    expect(url.searchParams.get('order_no')).toBe('订单 A&B')
    expect(url.searchParams.get('ticket_id')).toBe('17')
    expect(url.searchParams.get('access_token')).toBeNull()
    expect(url.searchParams.get('redirect')).toBeNull()
    expect(url.hash).toBe('#online-consultation')
  })

  it('returns login through the existing safe market route with the original work-order context', () => {
    const url = new URL(supportLoginHref('?role=c&ticket_no=CS-17&order_no=A%26B&redirect=evil'), 'https://example.test')
    expect(url.pathname).toBe('/market/login')
    expect(url.searchParams.get('redirect')).toBe('/customer-service?order_no=A%26B&ticket_no=CS-17')
  })
})
