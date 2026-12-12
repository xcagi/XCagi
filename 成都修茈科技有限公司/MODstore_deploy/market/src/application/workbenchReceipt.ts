export async function waitForReceipt<T>(
  ms: number,
  send: (signal: AbortSignal) => Promise<T>,
  owner?: AbortSignal,
): Promise<T> {
  owner?.throwIfAborted()
  const controller = new AbortController()
  const stop = () => controller.abort(owner?.reason)
  owner?.addEventListener('abort', stop, { once: true })
  const timer = setTimeout(() => controller.abort(new Error('等待回执超时')), ms)
  const cancelled = new Promise<never>((_, reject) => {
    controller.signal.addEventListener('abort', () => reject(controller.signal.reason), { once: true })
  })
  try {
    return await Promise.race([send(controller.signal), cancelled])
  } finally {
    clearTimeout(timer)
    owner?.removeEventListener('abort', stop)
  }
}
