import { createChineseUtterance, stopSpeaking } from '@/utils/tts'

// 浏览器取消播放时可能既不触发 end 也不触发 error。每轮只等待自己持有的播放。
export function createCallPlayback(paused: () => boolean) {
  let active: AbortController | undefined

  function stop() {
    active?.abort()
    stopSpeaking()
  }

  async function play(text: string, start: (signal: AbortSignal) => Promise<unknown>) {
    if (active) stop()
    const attempt = new AbortController()
    active = attempt
    const { signal } = attempt
    let timeout = false
    let timer: number | undefined
    const cancelled = new Promise<void>(resolve => {
      signal.addEventListener('abort', () => resolve(), { once: true })
    })
    // 留出合成启动时间，长回复按字数延长。用户主动暂停期间不扣时。
    let remaining = Math.min(600_000, 60_000 + text.length * 500)
    const tick = () => {
      if (active !== attempt || signal.aborted) return
      if (!paused()) remaining -= 1000
      if (remaining <= 0) {
        timeout = true
        stop()
      } else {
        timer = window.setTimeout(tick, 1000)
      }
    }
    timer = window.setTimeout(tick, 1000)
    try {
      await Promise.race([start(signal), cancelled])
      return timeout ? 'timeout' : signal.aborted ? 'cancelled' : 'done'
    } finally {
      window.clearTimeout(timer)
      if (active === attempt) active = undefined
    }
  }

  return { play, stop }
}

export function playSystemVoice(text: string, signal: AbortSignal): Promise<void> {
  if (!text.trim() || !window.speechSynthesis || signal.aborted) return Promise.resolve()
  return new Promise<void>(resolve => {
    const utterance = createChineseUtterance(text.trim())
    const done = () => {
      signal.removeEventListener('abort', done)
      utterance.onend = utterance.onerror = null
      resolve()
    }
    signal.addEventListener('abort', done, { once: true })
    utterance.onend = utterance.onerror = done
    try {
      window.speechSynthesis.cancel()
      window.speechSynthesis.speak(utterance)
    } catch {
      done()
    }
  })
}
