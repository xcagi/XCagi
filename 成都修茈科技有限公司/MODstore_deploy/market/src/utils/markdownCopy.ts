/** Bind the shared renderer's code-copy controls after rendering. */
export function bindMarkdownCopyButtons(host: ParentNode): void {
  const btns = Array.from(host.querySelectorAll<HTMLButtonElement>('.md-code__copy'))
  for (const btn of btns) {
    if (btn.dataset.bound === '1') continue
    btn.dataset.bound = '1'
    btn.addEventListener('click', async () => {
      const code = btn.parentElement?.parentElement?.querySelector('.md-code__body')?.textContent || ''
      try {
        await navigator.clipboard.writeText(code)
        const orig = btn.textContent
        btn.textContent = '已复制'
        window.setTimeout(() => {
          btn.textContent = orig || '复制'
        }, 1400)
      } catch {
        btn.textContent = '复制失败'
      }
    })
  }
}
