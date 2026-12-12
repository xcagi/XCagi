import { apiFetch } from '@/utils/apiBase'
import { readWithDeadline } from '@/utils/readDeadline'
import { normalizeVoiceTranscript } from '@/utils/voiceTranscript'

export function createVoiceRecognition(decodeWav: (blob: Blob, signal: AbortSignal) => Promise<Blob | null>) {
  const pending = new Set<AbortController>()

  async function read<T>(ms: number, operation: (signal: AbortSignal) => Promise<T>) {
    const owner = new AbortController()
    pending.add(owner)
    try {
      return await readWithDeadline(operation, ms, '语音识别超时，请再说一次', owner)
    } finally {
      pending.delete(owner)
    }
  }

  function cancel() {
    for (const owner of pending) owner.abort()
    pending.clear()
  }

  // WAV conversion and turn detection are optional. Keep the existing
  // transcription when either is unavailable, and let the caller check its cycle.
  function decode(blob: Blob) {
    return read(5_000, signal => decodeWav(blob, signal)).catch(() => null)
  }

  function turnComplete(wav: Blob, threshold: number) {
    return read(3_000, async signal => {
      const form = new FormData()
      form.append('file', wav, 'turn.wav')
      form.append('threshold', String(threshold))
      const response = await apiFetch('/api/voice/turn-detect', { method: 'POST', body: form, signal })
      if (!response.ok) return true
      const payload = (await response.json()) as { data?: { complete?: boolean } }
      return payload?.data?.complete !== false
    }).catch(() => true)
  }

  async function requestTranscript(blob: Blob, ext: string, signal: AbortSignal): Promise<string> {
    const form = new FormData()
    form.append('file', blob, `voice-call.${ext}`)
    const response = await apiFetch('/api/voice/transcribe', {
      method: 'POST',
      body: form,
      signal,
    })
    const raw = await response.text()
    let data: { success?: boolean; detail?: string; message?: string; error?: string; data?: { text?: string } } | null = null
    try { data = raw ? JSON.parse(raw) : null } catch { /* invalid json */ }
    if (!response.ok || !data || data.success === false) {
      throw new Error(String(data?.detail || data?.message || data?.error || raw || `HTTP ${response.status}`))
    }
    return normalizeVoiceTranscript(String(data.data?.text || ''))
  }

  function transcribe(blob: Blob, ext: string, attempts: 1 | 2) {
    return read(90_000, async signal => {
      for (let attempt = 1; attempt <= attempts; attempt++) {
        signal.throwIfAborted()
        try {
          const text = await requestTranscript(blob, ext, signal)
          if (text) return text
        } catch (error) {
          if (signal.aborted || attempt === attempts) throw error
        }
      }
      return ''
    })
  }

  return { cancel, decode, turnComplete, transcribe }
}
