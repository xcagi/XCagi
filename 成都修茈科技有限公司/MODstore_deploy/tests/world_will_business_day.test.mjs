import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import test from 'node:test'
import vm from 'node:vm'

const script = readFileSync(new URL('../../world-will.js', import.meta.url), 'utf8')
const roster = JSON.parse(script.match(/^var PUBLIC_HALL_ROSTER = (.+)$/m)[1])
// 00:05 in Beijing, still the previous calendar day in UTC.
const now = '2026-12-07T16:05:00Z'
const today = '2026-12-08'
const yesterday = '2026-12-07'

function hall(fields = {}) {
  const employees = roster.flatMap(dept => dept.employees)
  return {
    day: today, generated_at: now, departments: roster, employees,
    counts: { roster: employees.length, working: 3, alert: 1, idle: 8 }, feed: [],
    ...fields,
  }
}

async function openHall(responses, clock = now) {
  const elements = Object.fromEntries(['ww-meta', 'ww-sum', 'hall-report-title', 'hall-report',
    'hall-feed', 'hall-ai-driver', 'hall-goals'].map(id => [id, {
    innerHTML: '', textContent: '', querySelectorAll: () => [], addEventListener() {},
  }]))
  class Clock extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])) }
    static now() { return Date.parse(clock) }
  }
  const refresh = []
  vm.runInNewContext(script, {
    Date: Clock, Intl, window: { setInterval: callback => refresh.push(callback) },
    document: { getElementById: id => elements[id] },
    fetch: async url => ({ ok: !!responses[url], json: async () => responses[url] }),
  })
  await setImmediate()
  return { ...elements, async refreshAt(time) {
    clock = time
    await Promise.all(refresh.map(callback => callback()))
  } }
}

test('current hall keeps live counts and labels independently dated records', async () => {
  const page = await openHall({ '/api/public/company-hall': { ok: true, data: hall({
    feed: [
      { text: '当日执行回执', occurred_at: now, day: yesterday },
      { text: '历史行动', day: '2026-11-27', ts: '09:00' },
    ],
  }) } })
  assert.equal(page['hall-report-title'].textContent, '今日战报')
  assert.match(page['ww-sum'].innerHTML, /<strong>3<\/strong><span>真实工作中/)
  assert.match(page['hall-feed'].innerHTML, /今天/)
  assert.match(page['hall-feed'].innerHTML, /2026-11-27/)
  assert.doesNotMatch(page['hall-feed'].innerHTML, /仅有历史记录/)
})

test('a fresh snapshot built from an older business day keeps independent current receipts', async () => {
  const page = await openHall({
    '/api/public/company-hall': { ok: true, data: hall({
      day: '2026-11-27', day_stale: true,
      ai_driver: { state_label: '已巡检', last_checked_at: now },
      feed: [{ occurred_at: now, text: '当日执行回执' }],
    }) },
    '/api/public/action-board?source=github': { ok: true, data: {
      source: 'github_issues', goals: { items: [{ number: 7, title: '实际目标' }] },
    } },
  })
  assert.match(page['ww-meta'].innerHTML, /业务日 2026-12-08 · 来源业务日 2026-11-27/)
  assert.match(page['ww-sum'].innerHTML, /<strong>—<\/strong><span>真实工作中/)
  assert.match(page['hall-feed'].innerHTML, /当日执行回执/)
  assert.match(page['hall-ai-driver'].innerHTML, /已巡检/)
  assert.match(page['hall-goals'].innerHTML, /实际目标/)
})

test('a cached hall from before Beijing midnight does not populate today’s counters', async () => {
  const beforeMidnight = '2026-12-07T15:59:00Z'
  const page = await openHall({ '/download-company-hall.json': hall({
    day: yesterday, generated_at: beforeMidnight,
    feed: [{ day: yesterday, text: '昨日记录' }],
  }) }, beforeMidnight)
  assert.equal(page['hall-report-title'].textContent, '今日战报')
  await page.refreshAt(now)
  assert.equal(page['hall-report-title'].textContent, '今日运行状态待同步')
  assert.match(page['hall-feed'].innerHTML, /仅有历史记录/)
  assert.match(page['hall-feed'].innerHTML, /昨日记录/)
  assert.doesNotMatch(page['hall-report'].innerHTML, /最忙部门/)
})

test('legacy action-board fallback retains each event date and never supplies live counts', async () => {
  const page = await openHall({ '/download-action-board.json': {
    day: '2026-11-27', generated_at: now,
    trajectory: [{ day: '2026-11-26', ts: '08:00', title: '原始记录' }],
  } })
  assert.match(page['ww-meta'].innerHTML, /业务日 2026-12-08 · 来源业务日 2026-11-27/)
  assert.match(page['hall-feed'].innerHTML, /2026-11-26/)
  assert.match(page['hall-feed'].innerHTML, /仅有历史记录/)
  assert.equal(page['hall-report-title'].textContent, '今日运行状态待同步')
})

test('missing projections show the current business day and an unavailable feed', async () => {
  const page = await openHall({})
  assert.match(page['ww-meta'].innerHTML, /业务日 2026-12-08/)
  assert.match(page['hall-feed'].innerHTML, /公开行动记录待同步/)
  assert.doesNotMatch(page['hall-feed'].innerHTML, /今日（—）/)
})
