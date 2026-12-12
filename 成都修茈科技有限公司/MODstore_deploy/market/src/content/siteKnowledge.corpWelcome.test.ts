import { describe, it, expect } from 'vitest'
import { CORP_RECEPTION_GREETING, getCorpQuickActions, getCorpWelcomeTitle, getCorpWelcomeDesc, resolveCorpPageId } from './siteKnowledge'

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
    const greeting = getCorpWelcomeDesc('/index.html')
    expect(greeting).toBe(CORP_RECEPTION_GREETING)
    expect(greeting).toContain('修茈科技的小C')
    expect(greeting).toContain('整理需求找小X')
  })

  it('contact page keeps intake tasks', () => {
    const actions = getCorpQuickActions('/contact.html')
    expect(actions.some((a) => a.task === 'intake_fill')).toBe(true)
    expect(getCorpWelcomeTitle('/contact.html')).toContain('问卷')
  })
})
