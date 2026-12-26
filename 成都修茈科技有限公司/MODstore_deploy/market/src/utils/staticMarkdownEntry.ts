import { renderMarkdown } from './lightMarkdown'
import { bindMarkdownCopyButtons } from './markdownCopy'

declare global {
  interface Window {
    XCAGIMarkdown?: {
      render: typeof renderMarkdown
      bindCopyButtons: typeof bindMarkdownCopyButtons
    }
  }
}

if (typeof window !== 'undefined') {
  window.XCAGIMarkdown = { render: renderMarkdown, bindCopyButtons: bindMarkdownCopyButtons }
}
