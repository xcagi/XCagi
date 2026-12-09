import { describe, expect, it } from 'vitest'
import { assistantAvatarUrl } from './assistantAvatar'

describe('canonical assistant avatar', () => {
  it('uses the original female avatar for the public reception role', () => {
    expect(assistantAvatarUrl()).toMatch(/ai-butler-female-avatar-v1/)
    expect(assistantAvatarUrl(false)).toBe(assistantAvatarUrl())
  })

  it('keeps the original male avatar distinct for the advisor role', () => {
    expect(assistantAvatarUrl(true)).toMatch(/ai-butler-male-avatar-v1/)
    expect(assistantAvatarUrl(true)).not.toBe(assistantAvatarUrl())
  })
})
