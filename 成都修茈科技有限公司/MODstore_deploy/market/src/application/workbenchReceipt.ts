export async function waitForReceipt<T>(
  ms: number,
  send: (signal: AbortSignal) => Promise<T>,
  parent?: AbortSignal,
): Promise<T> {
  if (parent?.aborted) throw new Error('已停止等待回执')
  const controller = new AbortController()
  const stop = () => controller.abort(new Error('已停止等待回执'))
  const timer = setTimeout(() => controller.abort(new Error('等待回执超时')), ms)
  let rejectWait!: () => void
  const cancelled = new Promise<never>((_, reject) => {
    rejectWait = () => reject(controller.signal.reason)
    controller.signal.addEventListener('abort', rejectWait, { once: true })
  })
  parent?.addEventListener('abort', stop, { once: true })
  try {
    return await Promise.race([send(controller.signal), cancelled])
  } finally {
    clearTimeout(timer)
    controller.signal.removeEventListener('abort', rejectWait)
    parent?.removeEventListener('abort', stop)
  }
}
