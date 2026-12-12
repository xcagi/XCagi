import { afterEach, describe, expect, it, vi } from 'vitest'
import { xiaocLifeApi } from './xiaocLifeApi'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('小 C 管理端请求等待上限', () => {
  it('响应头返回后正文卡住仍能退出，下一次读取正常', async () => {
    vi.useFakeTimers()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, status: 200, text: () => new Promise(() => {}) })
      .mockResolvedValueOnce({ ok: true, status: 200, text: async () => '{"revision":7}' })
    vi.stubGlobal('fetch', fetch)
    const failure = vi.fn()
    const pending = xiaocLifeApi.read().catch(failure)
    await vi.advanceTimersByTimeAsync(12_000)
    expect(failure).toHaveBeenCalledWith(expect.objectContaining({ status: 408 }))
    await pending
    expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
    await expect(xiaocLifeApi.read()).resolves.toMatchObject({ revision: 7 })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('审批超时只提示核对，忽略迟到的结果且不重发', async () => {
    vi.useFakeTimers()
    let finish!: (response: Response) => void
    const fetch = vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          finish = resolve
        }),
    )
    vi.stubGlobal('fetch', fetch)
    const success = vi.fn()
    const failure = vi.fn()
    const request = xiaocLifeApi.approvePortfolio('proposal', 'reviewed').then(success, failure)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(failure).toHaveBeenCalledWith(expect.objectContaining({ status: 408 }))
    finish(new Response('{"decision_id":"proposal","status":"approved"}'))
    await request
    await vi.advanceTimersByTimeAsync(0)
    expect(success).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })
})
