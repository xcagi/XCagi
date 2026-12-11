/**
 * Bound the full read, including body decoding and adapters that ignore abort.
 * Publish to stores only after this promise resolves, never inside the callback.
 */
export async function readWithDeadline<T>(
  operation: (signal: AbortSignal) => Promise<T>,
  timeoutMs: number,
  message: string,
  controller = new AbortController(),
): Promise<T> {
  const { signal } = controller
  if (signal.aborted) throw signal.reason
  const timer = setTimeout(() => controller.abort(new Error(message)), timeoutMs)
  let abort!: () => void
  const cancelled = new Promise<never>((_, reject) => {
    abort = () => { clearTimeout(timer); reject(signal.reason) }
    signal.addEventListener('abort', abort, { once: true })
  })
  try {
    return await Promise.race([operation(signal), cancelled])
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', abort)
  }
}
