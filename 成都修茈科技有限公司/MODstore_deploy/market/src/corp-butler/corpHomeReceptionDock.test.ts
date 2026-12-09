import { afterEach, describe, expect, it, vi } from 'vitest'
import { bindHomeReceptionDock, homeEndInViewport } from './corpHomeReceptionDock'

const originalPage = document.body.dataset.page
let cleanup: (() => void) | undefined
afterEach(() => {
  cleanup?.()
  cleanup = undefined
  document.body.querySelectorAll('[data-home-dock-test]').forEach(el => el.remove())
  if (originalPage === undefined) delete document.body.dataset.page
  else document.body.dataset.page = originalPage
})

function section(className: string, top: number, height = 100) {
  const el = document.createElement('section')
  el.className = className
  el.dataset.homeDockTest = ''
  document.body.append(el)
  const position = { top }
  vi.spyOn(el, 'getBoundingClientRect').mockImplementation(() => ({
    x: 0, y: position.top, top: position.top, bottom: position.top + height,
    left: 0, right: 100, width: 100, height, toJSON: () => ({}),
  }))
  return { el, position }
}

describe('homepage reception dock', () => {
  it('hides the floating entry when either protected section is visible and restores it above them', () => {
    document.body.dataset.page = 'index'
    const cta = section('home-final-cta', window.innerHeight + 10)
    const footer = section('site-footer', window.innerHeight + 200)
    const setVisible = vi.fn()
    cleanup = bindHomeReceptionDock(setVisible, vi.fn())
    expect(setVisible).toHaveBeenLastCalledWith(false)
    cta.position.top = window.innerHeight - 1
    window.dispatchEvent(new Event('scroll'))
    expect(setVisible).toHaveBeenLastCalledWith(true)
    cta.position.top = -100
    footer.position.top = 0
    window.dispatchEvent(new Event('scroll'))
    expect(setVisible).toHaveBeenLastCalledWith(true)
    footer.position.top = window.innerHeight
    window.dispatchEvent(new Event('resize'))
    expect(setVisible).toHaveBeenLastCalledWith(false)
    expect(homeEndInViewport([cta.el, footer.el])).toBe(false)
    cleanup()
    cleanup = undefined
    setVisible.mockClear()
    window.dispatchEvent(new Event('scroll'))
    expect(setVisible).not.toHaveBeenCalled()
  })

  it('opens the same reception panel from an inline link but preserves modified clicks', () => {
    document.body.dataset.page = 'index'
    const { el } = section('home-final-cta', 10)
    const link = document.createElement('a')
    link.href = '/solutions.html?role=c#online-consultation'
    link.dataset.corpReceptionDock = ''
    const label = document.createElement('span')
    link.append(label)
    el.append(link)
    const open = vi.fn()
    cleanup = bindHomeReceptionDock(vi.fn(), open)
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    label.dispatchEvent(click)
    expect(click.defaultPrevented).toBe(true)
    expect(open).toHaveBeenCalledTimes(1)
    const modified = new MouseEvent('click', { bubbles: true, cancelable: true, ctrlKey: true })
    label.dispatchEvent(modified)
    expect(modified.defaultPrevented).toBe(false)
    expect(open).toHaveBeenCalledTimes(1)
  })

  it('leaves other website pages untouched', () => {
    document.body.dataset.page = 'pricing'
    section('site-footer', 0)
    const setVisible = vi.fn()
    cleanup = bindHomeReceptionDock(setVisible, vi.fn())
    expect(setVisible).not.toHaveBeenCalled()
  })
})
