import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'

// Exercise the actual checked-in browser asset, not a reimplementation of its grammar.
const source = readFileSync(new URL('../public/assets/zh-market/markdown.js', import.meta.url), 'utf8')
const browser = { window: {} }
runInNewContext(source, browser, { filename: 'markdown.js', timeout: 1000 })
const render = browser.window.XCAGIMarkdown.render

test('static market renders plain text, headings and emphasis', () => {
  assert.equal(render(''), '')
  assert.equal(render('普通咨询'), '<p class="md-p">普通咨询</p>')
  assert.equal(render('## 方案\n\n**价格**'), '<h2 class="md-h md-h2">方案</h2>\n<p class="md-p"><strong>价格</strong></p>')
})

test('static market keeps loose ordered steps grouped and preserves explicit starts', () => {
  const html = render('2. 整理\n\n3. 核对\n\n## 补充\n\n- 备注')
  assert.equal(html, '<ol class="md-list" start="2"><li class="md-li">整理</li><li class="md-li">核对</li></ol>\n<h2 class="md-h md-h2">补充</h2>\n<ul class="md-list"><li class="md-li">备注</li></ul>')
})

test('static market renders a table with the expected alignment and data', () => {
  const html = render('| 字段 | 数量 |\n| :---: | ---: |\n| 产品 | 3 |')
  assert.match(html, /<table class="md-table">/)
  assert.match(html, /<th style="text-align:center">字段<\/th>/)
  assert.match(html, /<td style="text-align:right">3<\/td>/)
})

test('static market preserves fenced code as literal content between paragraphs', () => {
  const html = render('前文\n```text\nA < B & C\n```\n后文 **完成**')
  assert.equal(html, '<p class="md-p">前文</p>\n<pre class="md-code"><code class="md-code__body" data-lang="text">A &lt; B &amp; C</code></pre>\n<p class="md-p">后文 <strong>完成</strong></p>')
})

test('static market preserves its existing link presentation and literal markup', () => {
  const html = render('[站内](/pricing.html) [外部](https://example.com)\n\n<b>原文</b>')
  assert.match(html, /<a href="\/pricing\.html" class="md-link">站内<\/a>/)
  assert.match(html, /<a href="https:\/\/example\.com" target="_blank" rel="noopener noreferrer" class="md-link">外部<\/a>/)
  assert.match(html, /&lt;b&gt;原文&lt;\/b&gt;/)
  assert.doesNotMatch(html, /<b>/)
})
