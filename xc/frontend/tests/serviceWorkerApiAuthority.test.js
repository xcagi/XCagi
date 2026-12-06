// @vitest-environment node
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { test } from 'vitest'

const origin = 'https://xcagi.example'
const source = readFileSync(new URL('../public/sw.js', import.meta.url), 'utf8')

function fixture() {
  const handlers = new Map()
  const reads = [], writes = [], requests = [], deleted = []
  const names = ['xcagi-v6', 'xcagi-static-v3', 'xcagi-api-v2', 'xcagi-v7', 'xcagi-static-v4']
  let network = async () => Response.json({ account: 'current', balance: 1 })
  const caches = {
    keys: async () => names,
    delete: async name => { deleted.push(name); return true },
    match: async request => {
      reads.push(request)
      return Response.json({ account: 'previous', balance: 999 })
    },
    open: async name => ({
      put: async request => { writes.push([name, request]) },
      addAll: async () => {},
    }),
  }
  runInNewContext(source, {
    URL, Response, Headers, console, caches,
    fetch: async (request, options) => {
      requests.push({ request, options })
      return network(request)
    },
    self: {
      location: { origin },
      addEventListener: (type, handler) => handlers.set(type, handler),
      clients: { claim: async () => {} },
      skipWaiting: async () => {},
    },
  })
  return {
    reads, writes, requests, deleted,
    setNetwork: fn => { network = fn },
    activate() {
      let result
      handlers.get('activate')({ waitUntil: promise => { result = promise } })
      return result
    },
    fetch(path, options) {
      let result
      handlers.get('fetch')({
        request: new Request(origin + path, options),
        respondWith: promise => { result = promise },
      })
      return result
    },
  }
}

test('I041: updated business facts come from network without cache reads or writes', async () => {
  const sw = fixture()
  const first = await sw.fetch('/api/orders')
  assert.equal(first.headers.get('X-Data-Source'), 'network')
  assert.equal((await first.json()).balance, 1)
  sw.setNetwork(async () => Response.json({ account: 'new', balance: 2 }))
  const second = await sw.fetch('/api/orders')
  assert.deepEqual(await second.json(), { account: 'new', balance: 2 })
  assert.equal(sw.requests.length, 2)
  assert.ok(sw.requests.every(call => call.options.cache === 'no-store'))
  assert.equal(sw.reads.length, 0)
  assert.equal(sw.writes.length, 0)
})

test('I041: offline cannot return previous-account, balance or task snapshots as success', async () => {
  const sw = fixture()
  sw.setNetwork(async () => { throw new Error('offline') })
  for (const path of ['/api/orders', '/api/auth/me', '/api/market/session-handoff', '/api-market/balance', '/api', '/api/tasks/export.csv']) {
    const result = await sw.fetch(path)
    assert.equal(result.status, 503, path)
    assert.equal(result.headers.get('Cache-Control'), 'no-store')
    assert.equal(result.headers.get('X-Data-Source'), 'offline-fallback')
    assert.deepEqual(await result.json(), { success: false, message: '网络连接不可用，请检查网络后重试', code: 'OFFLINE', data: null })
  }
  assert.equal(sw.reads.length, 0)
  assert.equal(sw.writes.length, 0)
})

test('I041: authorization revocation is preserved and range requests remain authoritative', async () => {
  const sw = fixture()
  sw.setNetwork(async () => new Response(null, { status: 403 }))
  assert.equal((await sw.fetch('/api/permissions')).status, 403)
  sw.setNetwork(async () => new Response('part', { status: 206 }))
  assert.equal((await sw.fetch('/api/files/1', { headers: { Range: 'bytes=0-3' } })).status, 206)
  assert.ok(sw.requests.every(call => call.options.cache === 'no-store'))
  assert.equal(sw.reads.length, 0)
  assert.equal(sw.writes.length, 0)
})

test('I041: activation retires old API and general caches; static resources still work', async () => {
  const sw = fixture()
  await sw.activate()
  assert.deepEqual(sw.deleted.sort(), ['xcagi-api-v2', 'xcagi-static-v3', 'xcagi-v6'])
  assert.equal((await sw.fetch('/assets/app.js')).status, 200)
  assert.equal(sw.reads.length, 1)
})

test('I041: mutations are not intercepted or queued by the worker', () => {
  const sw = fixture()
  assert.equal(sw.fetch('/api/orders', { method: 'POST', body: '{}' }), undefined)
  assert.equal(sw.requests.length, 0)
  assert.equal(sw.writes.length, 0)
})
