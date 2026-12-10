import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

describe('Sound Kit IM cues', () => {
  beforeEach(() => {
    vi.resetModules()
    localStorage.clear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('uses the bundled, distinct Sound Kit cues for incoming and sent messages', async () => {
    const play = vi.fn().mockResolvedValue(undefined)
    const AudioMock = vi.fn(function () {
      return { currentTime: 0, preload: '', play }
    })
    vi.stubGlobal('Audio', AudioMock)

    const { useImSounds } = await import('./useImSounds')
    const { setMode, playIncoming, playOutgoing } = useImSounds()
    setMode('all')
    await playIncoming('hello')
    playOutgoing()

    expect(AudioMock.mock.calls).toEqual([
      ['/sounds/im-in.m4a'],
      ['/sounds/im-send.m4a'],
    ])
    expect(play).toHaveBeenCalledTimes(2)
  })

  it('respects mute and notification-only settings without loading a sound', async () => {
    const AudioMock = vi.fn()
    vi.stubGlobal('Audio', AudioMock)
    const { useImSounds } = await import('./useImSounds')
    const { setMode, playIncoming, playOutgoing } = useImSounds()
    setMode('mute')
    await playIncoming('hello')
    playOutgoing()
    setMode('notify-only')
    playOutgoing()

    expect(AudioMock).not.toHaveBeenCalled()
  })
})
