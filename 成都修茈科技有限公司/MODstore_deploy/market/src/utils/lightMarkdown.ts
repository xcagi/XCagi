/**
 * 轻量 Markdown -> HTML 渲染器（自包含、零依赖）。
 *
 * 设计目标：
 * - 覆盖 chat 场景：标题、列表、引用、行内/块代码、表格、加粗/斜体/删除线、链接、图片、行内公式 \(...\)、块级公式 \[...\]、Mermaid 占位
 * - 安全：纯文本→HTML 全部走 escapeHtml；不解析任何 raw HTML 标签；链接 href 仅允许 http/https/mailto；图片同理
 * - 不引入 marked / dompurify 等外部依赖，控制 bundle 体积
 *
 * 输出规约：
 * - mermaid 代码块输出 <div class="md-mermaid" data-source="...">，调用方负责异步替换为渲染后的 SVG
 * - 块级公式输出 <div class="md-math md-math-block" data-tex="...">；行内公式输出 <span class="md-math md-math-inline" data-tex="...">
 * - 普通代码块输出 <pre class="md-code"><code class="md-code__body" data-lang="...">...</code></pre>，配合 <button class="md-code__copy"> 由调用方注入
 */

const VOID_PLACEHOLDER_PREFIX = '\u0000MD_PLACEHOLDER_'
const VOID_PLACEHOLDER_SUFFIX = '\u0001'

function escapeHtml(s: string): string {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function safeUrl(raw: string, image = false): string {
  const s = String(raw || '').trim()
  if (!s || /[\u0000-\u0020\u007f\\]/.test(s) || s.startsWith('//')) return ''
  if (/^https?:\/\//i.test(s)) return s
  if (!image && /^mailto:/i.test(s)) return s
  if (image && /^data:image\/(?:png|jpeg|gif|webp);base64,[a-z0-9+/=]+$/i.test(s)) return s
  // Relative website paths and anchors only; never launch arbitrary protocols.
  if (/^[^/?#]*:/.test(s)) return ''
  return s
}

interface _Placeholder {
  id: string
  html: string
}

/** 把所有「不参与后续行内/块解析」的片段抽出，先用占位符替换，最后再回填。 */
class PlaceholderTable {
  private items: Map<string, string> = new Map()
  private counter = 0

  push(html: string): string {
    const id = `${VOID_PLACEHOLDER_PREFIX}${this.counter}${VOID_PLACEHOLDER_SUFFIX}`
    this.counter += 1
    this.items.set(id, html)
    return id
  }

  has(text: string): boolean {
    return this.items.has(text)
  }

  flush(text: string): string {
    if (!this.items.size) return text
    let out = text
    for (const [id, html] of Array.from(this.items).reverse()) {
      out = out.split(id).join(html)
    }
    return out
  }
}

function inlineFormat(raw: string, ph: PlaceholderTable): string {
  let s = raw

  s = s.replace(/`([^`]+)`/g, (_m, code) => {
    return ph.push(`<code class="md-code-inline">${escapeHtml(code)}</code>`)
  })

  s = s.replace(/\\\[([\s\S]+?)\\\]/g, (_m, tex) => {
    return ph.push(`<div class="md-math md-math-block" data-tex="${escapeHtml(tex.trim())}">${escapeHtml(tex.trim())}</div>`)
  })
  s = s.replace(/\$\$([\s\S]+?)\$\$/g, (_m, tex) => {
    return ph.push(`<div class="md-math md-math-block" data-tex="${escapeHtml(tex.trim())}">${escapeHtml(tex.trim())}</div>`)
  })
  s = s.replace(/\\\(([^\n]+?)\\\)/g, (_m, tex) => {
    return ph.push(`<span class="md-math md-math-inline" data-tex="${escapeHtml(tex.trim())}">${escapeHtml(tex.trim())}</span>`)
  })

  s = escapeHtml(s)

  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;([^&]*)&quot;)?\)/g, (_m, alt, url, title) => {
    const u = safeUrl(url, true)
    if (!u || alt.includes(VOID_PLACEHOLDER_PREFIX) || title?.includes(VOID_PLACEHOLDER_PREFIX)) return alt
    const t = title ? ` title="${title}"` : ''
    return ph.push(`<img src="${u}" alt="${alt}"${t} class="md-img" />`)
  })

  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;([^&]*)&quot;)?\)/g, (_m, label, url, title) => {
    const u = safeUrl(url)
    if (!u || title?.includes(VOID_PLACEHOLDER_PREFIX)) return label
    const t = title ? ` title="${title}"` : ''
    return ph.push(`<a href="${u}"${t} target="_blank" rel="noopener noreferrer" class="md-link">${label}</a>`)
  })

  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<>()]+)(?=[)\s]|$)/g, (_m, lead, url) => {
    const u = safeUrl(url)
    if (!u) return _m
    return lead + ph.push(`<a href="${u}" target="_blank" rel="noopener noreferrer" class="md-link">${u}</a>`)
  })

  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
  s = s.replace(/__([^_\n]+)__/g, '<strong>$1</strong>')
  s = s.replace(/(^|[\s(>])\*([^*\n]+)\*(?=[\s).,!?;:]|$)/g, '$1<em>$2</em>')
  s = s.replace(/(^|[\s(>])_([^_\n]+)_(?=[\s).,!?;:]|$)/g, '$1<em>$2</em>')
  s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>')

  return s
}

function renderTable(rows: string[], formatInline: (text: string) => string): string {
  if (rows.length < 2) return ''
  const split = (line: string) =>
    line
      .replace(/^\|/, '')
      .replace(/\|\s*$/, '')
      .split('|')
      .map((c) => c.trim())
  const header = split(rows[0])
  const align = split(rows[1]).map((c) => {
    const left = c.startsWith(':')
    const right = c.endsWith(':')
    if (left && right) return 'center'
    if (right) return 'right'
    if (left) return 'left'
    return ''
  })
  const body = rows.slice(2).map(split)
  const th = header
    .map((c, i) => {
      const a = align[i] ? ` style="text-align:${align[i]}"` : ''
      return `<th${a}>${formatInline(c)}</th>`
    })
    .join('')
  const tr = body
    .map((row) => {
      const tds = row
        .map((c, i) => {
          const a = align[i] ? ` style="text-align:${align[i]}"` : ''
          return `<td${a}>${formatInline(c)}</td>`
        })
        .join('')
      return `<tr>${tds}</tr>`
    })
    .join('')
  return `<div class="md-table-wrap"><table class="md-table"><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table></div>`
}

function isTableHeaderSep(line: string): boolean {
  return /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(line)
}

/** 主入口：把 markdown 字符串渲染为安全 HTML 字符串。*/
export function renderMarkdown(src: string, compactInline?: (text: string) => string): string {
  const ph = new PlaceholderTable()
  // The compact butler uses its existing restricted link policy; share block parsing.
  const formatInline = compactInline ?? ((text: string) => inlineFormat(text, ph))
  // NUL is reserved for renderer-owned tokens; input must never impersonate one.
  const text = String(src ?? '').replaceAll('\u0000', '\uFFFD').replace(/\r\n?/g, '\n')

  const fenceMatcher = /(^|\n)```([\w+-]*)\s*\n([\s\S]*?)\n?```(?=\n|$)/g
  const tokenized = text.replace(fenceMatcher, (_m, lead, lang, code) => {
    const langSafe = String(lang || '')
      .toLowerCase()
      .slice(0, 24)
    if (compactInline) {
      return `${lead}${ph.push(`<pre class="bubble-code"><code>${escapeHtml(code)}</code></pre>`)}`
    }
    if (langSafe === 'mermaid') {
      return `${lead}${ph.push(`<div class="md-mermaid" data-source="${escapeHtml(code)}"></div>`)}`
    }
    const codeHtml = escapeHtml(code)
    const html =
      `<pre class="md-code"><div class="md-code__head"><span class="md-code__lang">${langSafe || 'text'}</span>` +
      `<button type="button" class="md-code__copy" data-copy="1" aria-label="复制代码">复制</button></div>` +
      `<code class="md-code__body" data-lang="${langSafe}">${codeHtml}</code></pre>`
    return `${lead}${ph.push(html)}`
  })

  const lines = tokenized.split('\n')
  const out: string[] = []
  let i = 0
  let inList: 'ul' | 'ol' | null = null
  let listIndent = 0
  let listStart = 1
  let listBuf: string[] = []

  const flushList = () => {
    if (!inList) return
    const start = inList === 'ol' && listStart !== 1 ? ` start="${listStart}"` : ''
    out.push(`<${inList} class="md-list"${start}>${listBuf.join('')}</${inList}>`)
    inList = null
    listBuf = []
  }

  const flushParagraph = (buf: string[]) => {
    if (!buf.length) return
    const joined = buf.join('\n').trim()
    if (!joined) return
    out.push(`<p class="md-p">${formatInline(joined)}</p>`)
  }

  let paraBuf: string[] = []

  while (i < lines.length) {
    const line = lines[i]

    if (ph.has(line)) {
      flushParagraph(paraBuf)
      paraBuf = []
      flushList()
      out.push(line)
      i += 1
      continue
    }

    if (!line.trim()) {
      flushParagraph(paraBuf)
      paraBuf = []
      // Blank lines between same-kind list items form a loose list, not a new list.
      // Look ahead only across whitespace; headings and other blocks still end it.
      if (inList) {
        let next = i + 1
        while (next < lines.length && !lines[next].trim()) next += 1
        const nextItem = lines[next]?.match(inList === 'ol' ? /^(\s*)\d+[.)]\s+.+$/ : /^(\s*)[-*+]\s+.+$/)
        if (nextItem && nextItem[1].length === listIndent) {
          i = next
          continue
        }
      }
      flushList()
      i += 1
      continue
    }

    const heading = line.match(/^ {0,3}(#{1,6})\s+(.+)$/)
    if (heading) {
      flushParagraph(paraBuf)
      paraBuf = []
      flushList()
      const lv = heading[1].length
      out.push(`<h${lv} class="md-h md-h${lv}">${formatInline(heading[2])}</h${lv}>`)
      i += 1
      continue
    }

    if (/^\s*(---|\*\*\*|___)\s*$/.test(line)) {
      flushParagraph(paraBuf)
      paraBuf = []
      flushList()
      out.push('<hr class="md-hr" />')
      i += 1
      continue
    }

    if (line.startsWith('>')) {
      flushParagraph(paraBuf)
      paraBuf = []
      flushList()
      const quote: string[] = []
      while (i < lines.length && lines[i].startsWith('>')) {
        quote.push(lines[i].replace(/^>\s?/, ''))
        i += 1
      }
      out.push(`<blockquote class="md-quote">${formatInline(quote.join('\n'))}</blockquote>`)
      continue
    }

    if (line.includes('|') && i + 1 < lines.length && isTableHeaderSep(lines[i + 1])) {
      flushParagraph(paraBuf)
      paraBuf = []
      flushList()
      const tableLines: string[] = [line, lines[i + 1]]
      i += 2
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        tableLines.push(lines[i])
        i += 1
      }
      out.push(renderTable(tableLines, formatInline))
      continue
    }

    const ulMatch = line.match(/^(\s*)([-*+])\s+(.+)$/)
    const olMatch = line.match(/^(\s*)(\d+)[.)]\s+(.+)$/)
    if (ulMatch || olMatch) {
      flushParagraph(paraBuf)
      paraBuf = []
      const indent = (ulMatch ? ulMatch[1] : (olMatch as RegExpMatchArray)[1]).length
      const kind: 'ul' | 'ol' = ulMatch ? 'ul' : 'ol'
      if (inList && inList !== kind) flushList()
      if (!inList) {
        inList = kind
        listIndent = indent
        const number = olMatch ? Number(olMatch[2]) : 1
        // Use only a bounded integer in the HTML attribute, never raw model text.
        listStart = Number.isSafeInteger(number) && number <= 2147483647 ? number : 1
      }
      const content = ulMatch ? ulMatch[3] : (olMatch as RegExpMatchArray)[3]
      listBuf.push(`<li class="md-li">${formatInline(content)}</li>`)
      i += 1
      continue
    } else if (inList) {
      flushList()
    }

    paraBuf.push(line)
    i += 1
  }
  flushParagraph(paraBuf)
  flushList()

  const html = out.join('\n')
  return ph.flush(html)
}

/** Display-only projection of the accumulated stream; the final reply is never truncated. */
export function streamingMarkdownSource(src: string): string {
  const text = String(src ?? '').replace(/\r\n?/g, '\n')
  const lines = text.split('\n')
  let fenceStart = -1
  for (let i = 0; i < lines.length; i++) {
    if (fenceStart < 0 && /^ {0,3}```[\w+-]*\s*$/.test(lines[i])) fenceStart = i
    else if (fenceStart >= 0 && /^ {0,3}```\s*$/.test(lines[i])) fenceStart = -1
  }
  // Do not render unfinished code fences as prose.
  if (fenceStart >= 0) return lines.slice(0, fenceStart).join('\n')
  const line = lines.pop() ?? ''
  if (/^ {0,3}```\s*$/.test(line)) return text
  const previous = lines.length ? lines.join('\n') + '\n' : ''
  if (/^\s*(?:#{1,6}|[-+*>]|\d+[.)]|`{1,2})\s*$/.test(line)) return previous
  const blockPrefix = line.match(/^\s*(?:#{1,6}|[-+*]|\d+[.)]|>)\s+/)?.[0] ?? ''
  let i = blockPrefix.length
  while (i < line.length) {
    const tail = line.slice(i)
    const complete = tail.match(/^(?:!?\[[^\]\n]+\]\([^)\s]+(?:\s+"[^"]*")?\)|\*\*[^*\n]+\*\*|__[^_\n]+__|~~[^~\n]+~~|`[^`\n]+`|\*[^*\n]+\*|_[^_\n]+_)/)
    if (complete) {
      i += complete[0].length
      continue
    }
    if (/^(?:!?\[|\*\*?|__?|~~?|`|!$)/.test(tail)) break
    i++
  }
  if (i === blockPrefix.length && blockPrefix) return previous
  return previous + line.slice(0, i)
}

/** 把 chat 文本中可能出现的「<<<XXX>>>」类内部协议片段隐藏（仅在直接对话场景使用）。*/
export function stripInternalMarkers(src: string): string {
  return String(src || '')
    .replace(/<<<PLAN_DETAILS>>>[\s\S]*?<<<END_PLAN_DETAILS>>>/gi, '')
    .replace(/<<<PLAN_OPTIONS>>>[\s\S]*?<<<END_PLAN_OPTIONS>>>/gi, '')
    .replace(/<<<CHECKLIST>>>[\s\S]*?<<<END>>>/gi, '')
    .replace(/<<<PLAN_DETAILS>>>[\s\S]*/gi, '')
    .replace(/<<<PLAN_OPTIONS>>>[\s\S]*/gi, '')
    .replace(/<<<CHECKLIST>>>[\s\S]*/gi, '')
    .replace(/<<<[A-Z_]+>>+[\s\S]*/gi, '')
    .replace(/```mermaid[\s\S]*?```/gi, '')
    .trim()
}
