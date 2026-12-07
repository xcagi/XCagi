import { describe, it, expect } from 'vitest'
import { getCorpQuickActions, getCorpWelcomeTitle, getCorpWelcomeDesc, resolveCorpPageId } from './siteKnowledge'

describe('siteKnowledge corp welcome', () => {
  it('resolves services page and returns KiKi quick actions', () => {
    expect(resolveCorpPageId('/services.html')).toBe('services')
    const actions = getCorpQuickActions('/services.html')
    expect(actions.length).toBeGreaterThanOrEqual(4)
    expect(actions.some((a) => a.label.includes('Excel'))).toBe(true)
    expect(actions.some((a) => a.task === 'navigate')).toBe(true)
  })

  it('returns page-specific welcome title on home', () => {
    const title = getCorpWelcomeTitle('/index.html')
    expect(title).toBe('小 C · 在线接待')
    expect(getCorpWelcomeDesc('/index.html')).toBe('您好，我是修茈科技的小 C，很高兴为您服务。请问今天有什么可以帮您？')
  })

  it('contact page keeps intake tasks', () => {
    const actions = getCorpQuickActions('/contact.html')
    expect(actions.some((a) => a.task === 'intake_fill')).toBe(true)
    expect(getCorpWelcomeTitle('/contact.html')).toContain('问卷')
  })
})
