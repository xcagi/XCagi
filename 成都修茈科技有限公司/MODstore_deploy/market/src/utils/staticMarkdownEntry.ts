import { renderMarkdown } from './lightMarkdown'

declare global {
  interface Window {
    XCAGIMarkdown?: {
      render: typeof renderMarkdown
    }
  }
}

if (typeof window !== 'undefined') {
  window.XCAGIMarkdown = { render: renderMarkdown }
}
