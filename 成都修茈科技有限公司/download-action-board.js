/**
 * 官网公开 GitHub Issue 双看板（只读）。
 * 同一个实时数据源依据 bug 标签互斥分类，禁止回退为内部 digest 条目。
 */
;(function () {
  'use strict'

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
  }

  function fetchBoard(url) {
    return fetch(url, { cache: 'no-store' })
      .then(function (r) {
        var ct = r.headers.get('content-type') || ''
        if (!r.ok || ct.indexOf('json') < 0) throw new Error('board ' + r.status)
        return r.json()
      })
      .then(function (payload) {
        if (!payload || payload.ok !== true || !payload.data ||
            payload.data.source !== 'github_issues') throw new Error('GitHub issue board unavailable')
        return payload.data
      })
  }

  function card(style, count, label) {
    return '<div class="progress-sum-card ' + style + '"><strong>' +
      esc(count) + '</strong><span>' + label + '</span></div>'
  }

  function renderBoard(boardKey, accent, data) {
    var board = data && data[boardKey]
    var meta = document.getElementById('board-meta')
    var sum = document.getElementById('board-sum')
    var list = document.getElementById('board-list')
    if (!meta || !sum || !list) return

    if (!board || !Array.isArray(board.items)) {
      meta.textContent = 'GitHub Issue 暂不可用'
      sum.innerHTML = ''
      list.innerHTML = '<div class="progress-empty">同步服务暂时不可用，页面将自动重试。<a href="https://github.com/xcagi/XCagi/issues" target="_blank" rel="noopener noreferrer">查看 GitHub 原始 Issue</a>。</div>'
      return
    }

    var s = board.summary || {}
    var items = board.items
    var stamp = new Date(data.generated_at)
    meta.textContent = (data.stale ? '同步暂缓 · 最近已验证数据 · ' : data.trajectory_status === 'unavailable' ? 'Issue 清单已同步 · 最近动态暂缓 · ' : 'GitHub Issue · ') + '共 ' + items.length + ' 条开放 · ' +
      (isNaN(stamp.getTime()) ? '只读公开' : '同步于 ' + stamp.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }))
    sum.innerHTML =
      card(accent === 'patch' ? 'is-p0' : 'is-blue', items.length, '开放 Issue') +
      card('is-todo', s.assigned || 0, '已分配') +
      card('is-ok', s.unassigned || 0, '未分配')

    if (!items.length) {
      list.innerHTML = '<div class="progress-empty">暂无开放 Issue。</div>'
      return
    }

    list.innerHTML = items.map(function (it) {
      var number = Number(it.number)
      var url = 'https://github.com/xcagi/XCagi/issues/' + number
      var priority = /^P[0-3]$/.test(it.priority || '') ? it.priority : ''
      var labels = Array.isArray(it.labels) ? it.labels.join(' · ') : ''
      return (
        '<article class="progress-item">' +
        '<span class="progress-pri ' + (priority ? priority.toLowerCase() : '') + '">' +
        esc(priority || '#' + number) + '</span>' +
        '<div><h2><a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' +
        esc(it.title) + '</a></h2>' +
        '<div class="progress-item-meta"><span>#' + esc(number) + '</span><span>' +
        esc(labels || '无标签') + '</span><span>' +
        esc(it.owner || '未分配') + '</span></div></div>' +
        '<span class="progress-status">开放</span></article>'
      )
    }).join('')
  }

  function boot() {
    var boardKey = document.body.getAttribute('data-board') || 'breakpoints'
    var accent = document.body.getAttribute('data-accent') || 'patch'
    function refresh() {
      fetchBoard('/api/public/action-board?source=github')
        .then(function (data) {
          renderBoard(boardKey, accent, data)
          window.setTimeout(refresh, data.stale || data.trajectory_status === 'unavailable' ? 30000 : 60000)
        })
        .catch(function () {
          renderBoard(boardKey, accent, null)
          window.setTimeout(refresh, 30000)
        })
    }
    refresh()
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot)
  else boot()
})()
