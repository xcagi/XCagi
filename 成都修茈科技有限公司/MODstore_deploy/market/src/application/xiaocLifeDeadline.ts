import { ApiError } from '../infrastructure/http/client'

// Cover body parsing as well as adapters that ignore cancellation.
export async function withLifeDeadline<T>(request: (signal: AbortSignal) => Promise<T>, waitMs = 12_000): Promise<T> {
  const controller = new AbortController()
  let timer!: ReturnType<typeof setTimeout>
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new ApiError('小 C 请求超时，请核对当前状态。', 408))
      controller.abort()
    }, waitMs)
  })
  try {
    return await Promise.race([request(controller.signal), deadline])
  } finally {
    clearTimeout(timer)
  }
}
