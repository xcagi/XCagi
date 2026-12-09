import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/core'
import NotificationInbox from './NotificationInbox.vue'

vi.mock('@/api/core', () => ({ api: { get: vi.fn(), post: vi.fn() } }))
enableAutoUnmount(afterEach)
afterEach(() => {
  vi.resetAllMocks()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const inbox = '/api/mobile/v1/notifications/inbox'
function notice(id: number, title: string, read = false) {
  return { id, title, body: title + '正文', is_read: read, read_at: read ? '2026-11-26T03:00:00Z' : null }
}
function page(notifications: ReturnType<typeof notice>[], next_before_id: number | null = null) {
  return { success: true, data: { notifications, next_before_id } }
}

describe('NotificationInbox', () => {
  it('shows cursor pages, deduplicates overlapping rows and applies only the confirmed read receipt', async () => {
    const first = notice(4, '审批结果')
    const older = notice(3, '任务回执')
    let release!: (response: ReturnType<typeof page>) => void
    vi.mocked(api.get).mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
      .mockResolvedValueOnce(page([first, older]))
    vi.mocked(api.post).mockResolvedValueOnce({ success: true, data: notice(4, '审批结果', true) })
    const view = mount(NotificationInbox, { props: { scopeKey: 'tenant:1' } })
    await view.vm.$nextTick()
    expect(view.get('[role="status"]').text()).toContain('正在同步')
    release(page([first], 4))
    await flushPromises()
    const button = (label: string) => view.findAll('button').find(item => item.text() === label)!
    await button('更早通知').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(inbox, { limit: 50, before_id: 4 }, { signal: expect.any(AbortSignal) })
    expect(view.findAll('article').map(item => item.get('strong').text())).toEqual(['审批结果', '任务回执'])
    expect(button('更早通知')).toBeUndefined()
    await view.get('article button').trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledExactlyOnceWith(
      '/api/mobile/v1/notifications/4/read', {}, { signal: expect.any(AbortSignal) },
    )
    expect(view.get('article').get('span').text()).toBe('已读')
    expect(view.get('article').find('button').exists()).toBe(false)
  })

  it('keeps a notification unread after a mismatched receipt and shows an explicit retry', async () => {
    vi.mocked(api.get)
      .mockResolvedValueOnce(page([notice(4, '审批结果')]))
      .mockResolvedValueOnce({ success: false })
      .mockResolvedValueOnce(page([]))
    vi.mocked(api.post).mockResolvedValueOnce({ success: true, data: notice(8, '其他通知', true) })
    const view = mount(NotificationInbox, { props: { scopeKey: 'tenant:1' } })
    await flushPromises()
    await view.get('article button').trigger('click')
    await flushPromises()
    expect(view.get('article span').text()).toBe('未读')
    expect(view.get('[role="alert"]').text()).toContain('未收到已读回执')
    await view.get('header button').trigger('click')
    await flushPromises()
    expect(view.get('[role="alert"]').text()).toContain('通知同步失败')
    await view.get('header button').trigger('click')
    await flushPromises()
    expect(view.text()).toContain('暂无通知')
  })

  it('retires an old account read, polls only while visible and stops after unmount', async () => {
    vi.useFakeTimers()
    let release!: (response: ReturnType<typeof page>) => void
    vi.mocked(api.get).mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
      .mockResolvedValue(page([notice(7, '当前账号')]))
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    const view = mount(NotificationInbox, { props: { scopeKey: 'tenant:1' } })
    const oldSignal = vi.mocked(api.get).mock.calls[0][2]?.signal
    await view.setProps({ scopeKey: 'tenant:2' })
    await flushPromises()
    expect(oldSignal?.aborted).toBe(true)
    release(page([notice(4, '上个账号')]))
    await flushPromises()
    expect(view.get('article').text()).toContain('当前账号')
    expect(view.text()).not.toContain('上个账号')

    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.get).toHaveBeenCalledTimes(2)
    visibility.mockReturnValue('visible')
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(api.get).toHaveBeenCalledTimes(3)
    view.unmount()
    await vi.advanceTimersByTimeAsync(10_000)
    document.dispatchEvent(new Event('visibilitychange'))
    expect(api.get).toHaveBeenCalledTimes(3)
  })

  it('keeps 200 authorized notifications through 100 visible refreshes without reloading older pages', async () => {
    vi.useFakeTimers()
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    const rows = Array.from({ length: 200 }, (_, i) => notice(200 - i, '通知' + (200 - i)))
    const get = vi.mocked(api.get)
    for (let i = 0; i < 4; i++) {
      get.mockResolvedValueOnce(page(rows.slice(i * 50, (i + 1) * 50), i === 3 ? null : 151 - i * 50))
    }
    get.mockResolvedValue(page(rows))
    const view = mount(NotificationInbox, { props: { scopeKey: 'tenant:1' } })
    await flushPromises()
    for (let i = 0; i < 3; i++) {
      await view.findAll('button').find(item => item.text() === '更早通知')!.trigger('click')
      await flushPromises()
    }
    expect(view.findAll('article')).toHaveLength(200)
    for (let i = 0; i < 100; i++) {
      await vi.advanceTimersByTimeAsync(10_000)
      expect(view.findAll('article')).toHaveLength(200)
    }
    expect(get).toHaveBeenCalledTimes(104)
    for (const call of get.mock.calls.slice(4)) {
      expect(call[1]).toEqual({ limit: 200, before_id: undefined })
    }
  })

  it('refreshes older read receipts and removes history no longer returned by the authorized endpoint', async () => {
    const rows = Array.from({ length: 100 }, (_, i) => notice(100 - i, '通知' + (100 - i)))
    const refreshed = rows.filter(row => row.id !== 15).map(row => row.id === 20 ? notice(20, '通知20', true) : row)
    vi.mocked(api.get)
      .mockResolvedValueOnce(page(rows.slice(0, 50), 51))
      .mockResolvedValueOnce(page(rows.slice(50)))
      .mockResolvedValueOnce(page(refreshed))
    const view = mount(NotificationInbox, { props: { scopeKey: 'tenant:1' } })
    await flushPromises()
    await view.findAll('button').find(item => item.text() === '更早通知')!.trigger('click')
    await flushPromises()
    await view.get('header button').trigger('click')
    await flushPromises()
    const articles = view.findAll('article')
    expect(articles).toHaveLength(99)
    expect(articles.some(item => item.get('strong').text() === '通知15')).toBe(false)
    expect(articles.find(item => item.get('strong').text() === '通知20')!.get('span').text()).toBe('已读')
    expect(api.get).toHaveBeenLastCalledWith(inbox, { limit: 100, before_id: undefined }, { signal: expect.any(AbortSignal) })
  })

  it('revalidates ranges beyond the server page limit and publishes only a complete refresh', async () => {
    const rows = Array.from({ length: 300 }, (_, i) => notice(300 - i, '通知' + (300 - i)))
    const get = vi.mocked(api.get)
    for (let i = 0; i < 5; i++) {
      get.mockResolvedValueOnce(page(rows.slice(i * 50, (i + 1) * 50), 251 - i * 50))
    }
    get.mockResolvedValueOnce(page(rows.slice(0, 200), 101))
      .mockResolvedValueOnce({ success: false })
      .mockResolvedValueOnce(page(rows.slice(0, 200), 101))
      .mockResolvedValueOnce(page(rows.slice(200, 250), 51))
      .mockResolvedValueOnce(page(rows.slice(250)))
    const view = mount(NotificationInbox, { props: { scopeKey: 'tenant:1' } })
    await flushPromises()
    for (let i = 0; i < 4; i++) {
      await view.findAll('button').find(item => item.text() === '更早通知')!.trigger('click')
      await flushPromises()
    }
    const refresh = view.get('header button')
    await refresh.trigger('click')
    await flushPromises()
    expect(view.findAll('article')).toHaveLength(250)
    expect(view.get('[role="alert"]').text()).toContain('通知同步失败')
    await refresh.trigger('click')
    await flushPromises()
    expect(view.findAll('article')).toHaveLength(250)
    expect(get.mock.calls.slice(-2).map(call => call[1])).toEqual([
      { limit: 200, before_id: undefined },
      { limit: 50, before_id: 101 },
    ])
    await view.findAll('button').find(item => item.text() === '更早通知')!.trigger('click')
    await flushPromises()
    expect(get.mock.calls.at(-1)?.[1]).toEqual({ limit: 50, before_id: 51 })
    expect(view.findAll('article')).toHaveLength(300)
  })

})
