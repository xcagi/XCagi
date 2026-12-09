/** 首页底部的联系横幅与页脚优先于悬浮接待入口。 */
export function homeEndInViewport(sections: readonly Element[]): boolean {
  return sections.some(section => {
    const rect = section.getBoundingClientRect()
    return rect.width > 0 && rect.height > 0
      && rect.bottom > 0 && rect.top < window.innerHeight
      && rect.right > 0 && rect.left < window.innerWidth
  })
}

/** 离开底部区域恢复原悬浮位置；不修改用户拖动坐标或会话。 */
export function bindHomeReceptionDock(
  setEndVisible: (visible: boolean) => void,
  openReception: () => void,
): () => void {
  if (document.body.dataset.page !== 'index') return () => {}
  const sections = Array.from(document.querySelectorAll('.home-final-cta, .site-footer'))
  if (!sections.length) return () => {}
  const sync = () => setEndVisible(homeEndInViewport(sections))
  const openDock = (event: MouseEvent) => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    const link = event.target instanceof Element && event.target.closest('a[data-corp-reception-dock]')
    if (!link || !sections.some(section => section.contains(link))) return
    event.preventDefault()
    openReception()
  }
  // 同步首屏、滚动和窗口变化；观察器补充异步内容导致的布局变化。
  const observer = typeof IntersectionObserver === 'function' ? new IntersectionObserver(sync) : undefined
  sections.forEach(section => observer?.observe(section))
  window.addEventListener('scroll', sync, { passive: true })
  window.addEventListener('resize', sync)
  document.addEventListener('click', openDock)
  sync()
  return () => {
    observer?.disconnect()
    window.removeEventListener('scroll', sync)
    window.removeEventListener('resize', sync)
    document.removeEventListener('click', openDock)
  }
}
