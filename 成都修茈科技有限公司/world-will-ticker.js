/**
 * 公开工作轨迹：与工作目标、断点清单共用匿名 GitHub 行动板。
 * 只展示最近真实 PR/Issue 更新及其当前状态，不将其推断为 AI 执行或生产验收。
 */
;(function () {
  'use strict'

  var lastHtml = ''
  var issueUrl = /^https:\/\/github\.com\/xcagi\/XCagi\/(?:pull|issues)\/[1-9]\d*$/

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
  }

  function itemHtml(it, duplicate) {
    return (
      '<a class="world-will__item" href="' + esc(it.href) + '"' +
      (duplicate ? ' tabindex="-1" aria-hidden="true"' : '') + '>' +
      '<time class="world-will__ts" datetime="' + esc(it.updated_at || '') + '">' +
      esc(it.ts || '') + '</time>' +
      '<span class="world-will__text">' + esc(it.text || '') + '</span></a>'
    )
  }

  function render(data, message) {
    var items = data ? data.trajectory.filter(function (it) {
      return it && typeof it.href === 'string' && issueUrl.test(it.href)
    }) : []
    var note = message || (data && data.stale
      ? '同步暂缓 · 最近已验证数据（' + String(data.generated_at || '') + '）'
      : '')
    if (!items.length && !note) note = '暂无可公开的 GitHub 更新'
    var rail = note ? '<span class="world-will__item"><span class="world-will__text">' +
      esc(note) + '</span></span>' : ''
    rail += items.map(function (it) { return itemHtml(it, false) }).join('')
    if (items.length) rail += items.map(function (it) { return itemHtml(it, true) }).join('')
    return (
      '<aside class="world-will" aria-label="公开工作轨迹 · GitHub 最近更新">' +
      '<a class="world-will__label" href="/world-will" title="打开世界意志">' +
      (data && !data.stale ? '<span class="world-will__dot" aria-hidden="true"></span>' : '') +
      '最近更新</a><div class="world-will__track"><div class="world-will__rail">' +
      rail + '</div></div></aside>'
    )
  }

  function mount(html) {
    var slot = document.querySelector('[data-world-will-mount]')
    var header = document.querySelector('header.site-header')
    if (!(slot || header)) return
    var existing = document.querySelector('.world-will')
    if (existing && html === lastHtml) return
    if (existing) {
      existing.outerHTML = html
    } else if (slot) {
      slot.insertAdjacentHTML('afterbegin', html)
    } else {
      header.insertAdjacentHTML('afterend', html)
    }
    if (slot) {
      var mounted = slot.querySelector('.world-will')
      if (mounted) mounted.classList.add('world-will--inline')
    }
    lastHtml = html
  }

  function refresh() {
    var delay = 60000
    fetch('/api/public/action-board?source=github', { cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) throw new Error('board ' + res.status)
        return res.json()
      })
      .then(function (payload) {
        var data = payload && payload.data
        if (!payload || payload.ok !== true || !data ||
            data.source !== 'github_issues' ||
            data.trajectory_source !== 'github_recent_updates' ||
            !Array.isArray(data.trajectory)) {
          throw new Error('GitHub trajectory unavailable')
        }
        if (data.stale) delay = 30000
        mount(render(data))
      })
      .catch(function () {
        // Do not replace missing/withdrawn GitHub evidence with an old digest.
        delay = 30000
        mount(render(null, 'GitHub 工作轨迹暂不可用，正在自动重试'))
      })
      .finally(function () {
        window.setTimeout(refresh, delay)
      })
  }

  mount(render(null, '正在同步 GitHub 工作轨迹…'))
  refresh()
})()
