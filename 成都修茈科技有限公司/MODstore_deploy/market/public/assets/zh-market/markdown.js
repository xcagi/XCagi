/**
 * 在线咨询气泡文案：轻量 Markdown -> 安全 HTML（零依赖）。
 * 与 market/src/utils/lightMarkdown.ts、butlerBubbleText.ts 同源：
 * 纯文本全部先转义、不解析任何 raw HTML；链接仅允许 http(s)、mailto 与站内路径。
 */
(function () {
  'use strict';

  const PH_PREFIX = '\u0000MD_PH_';
  const PH_SUFFIX = '\u0001';

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function safeUrl(raw, image) {
    const s = String(raw || '').trim();
    if (!s || /[\u0000-\u0020\u007f\\]/.test(s) || s.indexOf('//') === 0) return '';
    if (/^https?:\/\//i.test(s)) return s;
    if (!image && /^mailto:/i.test(s)) return s;
    if (/^[^/?#]*:/.test(s)) return '';
    if (s.charAt(0) !== '/') return '';
    return s;
  }

  function makePlaceholders() {
    const items = [];
    let counter = 0;
    return {
      push(html) {
        const id = PH_PREFIX + counter + PH_SUFFIX;
        counter += 1;
        items.push([id, html]);
        return id;
      },
      has(text) {
        return items.some((pair) => pair[0] === text);
      },
      flush(text) {
        let out = text;
        for (let i = items.length - 1; i >= 0; i -= 1) {
          out = out.split(items[i][0]).join(items[i][1]);
        }
        return out;
      }
    };
  }

  function inlineFormat(raw, ph) {
    let s = String(raw == null ? '' : raw);
    s = s.replace(/`([^`\n]+)`/g, (m, code) => ph.push('<code class="md-code-inline">' + escapeHtml(code) + '</code>'));
    s = escapeHtml(s);
    s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, url) => {
      const u = safeUrl(url, true);
      if (!u) return alt;
      return ph.push('<img src="' + u + '" alt="' + alt + '" class="md-img" loading="lazy" />');
    });
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, label, url) => {
      const u = safeUrl(url, false);
      if (!u) return label;
      const extra = /^https?:\/\//i.test(u) ? ' target="_blank" rel="noopener noreferrer"' : '';
      return ph.push('<a href="' + u + '"' + extra + ' class="md-link">' + label + '</a>');
    });
    s = s.replace(/(^|[\s(（])(https?:\/\/[^\s<>()（）]+)/g, (m, lead, url) => {
      const trimmed = url.replace(/[.,;!?。，；！？）)]+$/, '');
      const tail = url.slice(trimmed.length);
      const u = safeUrl(trimmed, false);
      if (!u) return m;
      return lead + ph.push('<a href="' + u + '" target="_blank" rel="noopener noreferrer" class="md-link">' + trimmed + '</a>') + tail;
    });
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/__([^_\n]+)__/g, '<strong>$1</strong>');
    s = s.replace(/(^|[\s(>])\*([^*\n]+)\*(?=[\s).,!?;:，。；：！？]|$)/g, '$1<em>$2</em>');
    s = s.replace(/(^|[\s(>])_([^_\n]+)_(?=[\s).,!?;:，。；：！？]|$)/g, '$1<em>$2</em>');
    s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
    return s.replace(/\n/g, '<br>');
  }

  function isTableHeaderSep(line) {
    return /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(line);
  }

  function splitRow(line) {
    return line
      .replace(/^\|/, '')
      .replace(/\|\s*$/, '')
      .split('|')
      .map((cell) => cell.trim());
  }

  function renderTable(rows, formatInline) {
    if (rows.length < 2) return '';
    const header = splitRow(rows[0]);
    const align = splitRow(rows[1]).map((cell) => {
      const left = cell.charAt(0) === ':';
      const right = cell.charAt(cell.length - 1) === ':';
      if (left && right) return 'center';
      if (right) return 'right';
      if (left) return 'left';
      return '';
    });
    const body = rows.slice(2).map(splitRow);
    const th = header
      .map((cell, i) => '<th' + (align[i] ? ' style="text-align:' + align[i] + '"' : '') + '>' + formatInline(cell) + '</th>')
      .join('');
    const tr = body
      .map((row) => '<tr>' + row.map((cell, i) => '<td' + (align[i] ? ' style="text-align:' + align[i] + '"' : '') + '>' + formatInline(cell) + '</td>').join('') + '</tr>')
      .join('');
    return '<div class="md-table-wrap"><table class="md-table"><thead><tr>' + th + '</tr></thead><tbody>' + tr + '</tbody></table></div>';
  }

  function renderMarkdown(src) {
    const ph = makePlaceholders();
    const formatInline = (text) => inlineFormat(text, ph);
    const text = String(src == null ? '' : src).replace(/\u0000/g, '\uFFFD').replace(/\r\n?/g, '\n');
    const tokenized = text.replace(/(^|\n)```([\w+-]*)[ \t]*\n([\s\S]*?)\n?```(?=\n|$)/g, (m, lead, lang, code) => {
      const safeLang = String(lang || '').toLowerCase().slice(0, 24);
      return lead + ph.push('<pre class="md-code"><code class="md-code__body" data-lang="' + escapeHtml(safeLang || 'text') + '">' + escapeHtml(code) + '</code></pre>');
    });
    const lines = tokenized.split('\n');
    const out = [];
    let i = 0;
    let listKind = '';
    let listIndent = 0;
    let listStart = 1;
    let listBuf = [];
    let paraBuf = [];

    function flushList() {
      if (!listKind) return;
      const start = listKind === 'ol' && listStart !== 1 ? ' start="' + listStart + '"' : '';
      out.push('<' + listKind + ' class="md-list"' + start + '>' + listBuf.join('') + '</' + listKind + '>');
      listKind = '';
      listBuf = [];
    }

    function flushParagraph() {
      if (!paraBuf.length) return;
      const joined = paraBuf.join('\n').trim();
      paraBuf = [];
      if (!joined) return;
      out.push('<p class="md-p">' + formatInline(joined) + '</p>');
    }

    while (i < lines.length) {
      const line = lines[i];
      if (ph.has(line)) {
        flushParagraph();
        flushList();
        out.push(line);
        i += 1;
        continue;
      }
      if (!line.trim()) {
        flushParagraph();
        if (listKind) {
          let next = i + 1;
          while (next < lines.length && !lines[next].trim()) next += 1;
          const nextItem = lines[next] && lines[next].match(listKind === 'ol' ? /^(\s*)\d+[.)]\s+.+$/ : /^(\s*)[-*+]\s+.+$/);
          if (nextItem && nextItem[1].length === listIndent) {
            i = next;
            continue;
          }
        }
        flushList();
        i += 1;
        continue;
      }
      const heading = line.match(/^ {0,3}(#{1,6})\s+(.+)$/);
      if (heading) {
        flushParagraph();
        flushList();
        const lv = heading[1].length;
        out.push('<h' + lv + ' class="md-h md-h' + lv + '">' + formatInline(heading[2]) + '</h' + lv + '>');
        i += 1;
        continue;
      }
      if (/^\s*(---|\*\*\*|___)\s*$/.test(line)) {
        flushParagraph();
        flushList();
        out.push('<hr class="md-hr" />');
        i += 1;
        continue;
      }
      if (line.indexOf('>') === 0) {
        flushParagraph();
        flushList();
        const quote = [];
        while (i < lines.length && lines[i].indexOf('>') === 0) {
          quote.push(lines[i].replace(/^>\s?/, ''));
          i += 1;
        }
        out.push('<blockquote class="md-quote">' + formatInline(quote.join('\n')) + '</blockquote>');
        continue;
      }
      if (line.indexOf('|') >= 0 && i + 1 < lines.length && isTableHeaderSep(lines[i + 1])) {
        flushParagraph();
        flushList();
        const tableLines = [line, lines[i + 1]];
        i += 2;
        while (i < lines.length && lines[i].indexOf('|') >= 0 && lines[i].trim()) {
          tableLines.push(lines[i]);
          i += 1;
        }
        out.push(renderTable(tableLines, formatInline));
        continue;
      }
      const ulMatch = line.match(/^(\s*)([-*+])\s+(.+)$/);
      const olMatch = line.match(/^(\s*)(\d+)[.)]\s+(.+)$/);
      if (ulMatch || olMatch) {
        flushParagraph();
        const indent = (ulMatch ? ulMatch[1] : olMatch[1]).length;
        const kind = ulMatch ? 'ul' : 'ol';
        if (listKind && listKind !== kind) flushList();
        if (!listKind) {
          listKind = kind;
          listIndent = indent;
          const number = olMatch ? Number(olMatch[2]) : 1;
          listStart = Number.isSafeInteger(number) && number <= 2147483647 ? number : 1;
        }
        const content = ulMatch ? ulMatch[3] : olMatch[3];
        listBuf.push('<li class="md-li">' + formatInline(content) + '</li>');
        i += 1;
        continue;
      } else if (listKind) {
        flushList();
      }
      paraBuf.push(line);
      i += 1;
    }
    flushParagraph();
    flushList();
    return ph.flush(out.join('\n'));
  }

  window.XCAGIMarkdown = { render: renderMarkdown };
})();
