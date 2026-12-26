/** Bind the shared renderer's code-copy controls after rendering. */
export function bindMarkdownCopyButtons(host: ParentNode): void {
  const btns = Array.from(host.querySelectorAll<HTMLButtonElement>('.md-code__copy'))
  for (const btn of btns) {
    if (btn.dataset.bound === '1') continue
    btn.dataset.bound = '1'
    const originalText = btn.textContent || '复制'
    let attempt = 0
    btn.addEventListener('click', async () => {
      const current = ++attempt
      const code = btn.parentElement?.parentElement?.querySelector('.md-code__body')?.textContent || ''
      try {
        await navigator.clipboard.writeText(code)
        if (current !== attempt) return
        btn.textContent = '已复制'
        window.setTimeout(() => {
          if (current === attempt) btn.textContent = originalText
        }, 1400)
      } catch {
        if (current === attempt) btn.textContent = '复制失败'
      }
    })
  }
}
