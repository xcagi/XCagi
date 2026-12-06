import assert from 'node:assert/strict'
import fs from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const adminRoot = fileURLToPath(new URL('..', import.meta.url))
const runtimeDir = path.resolve(adminRoot, '../.runtime')

test('admin development and preview follow the web API independently of the enterprise API', async t => {
  const fixture = fs.mkdtempSync(path.join(tmpdir(), 'xcagi-web-ports-'))
  t.after(() => fs.rmSync(fixture, { recursive: true, force: true }))
  // The real config reads its sibling runtime directory. Redirect only those reads
  // so a running developer server and its own port markers are never touched.
  for (const method of ['existsSync', 'readFileSync']) {
    const original = fs[method]
    t.mock.method(fs, method, (file, ...args) => {
      const localMarker = typeof file === 'string' && path.dirname(file) === runtimeDir
      return original(localMarker ? path.join(fixture, path.basename(file)) : file, ...args)
    })
  }
  fs.writeFileSync(path.join(fixture, 'api.port'), '5007')
  const originalEnv = process.env
  process.env = { ...originalEnv }
  t.after(() => { process.env = originalEnv })
  delete process.env.VITE_API_BASE
  process.env.VITE_MODSTORE_BASE = 'https://market.example.test'
  delete process.env.ADMIN_API_PORT

  async function check(scenario, expected) {
    const { default: configure } = await import(`../vite.config.js?case=${scenario}`)
    const config = configure({ command: 'serve', mode: 'development' })
    assert.equal(path.resolve(config.root), path.resolve(adminRoot))
    assert.equal(config.base, '/admin/')
    assert.equal(config.build.outDir, path.resolve(adminRoot, '../templates/admin-vue-dist'))
    for (const { proxy } of [config.server, config.preview]) {
      assert.equal(proxy['/api'].target, expected, scenario)
      for (const pathname of ['/api/ops/autonomy/work-orders', '/api/ops/autonomy/work-orders/wo-1/owner-decision', '/api/admin/production-line/event-rail/status']) {
        const matched = Object.entries(proxy).find(([prefix]) => pathname.startsWith(prefix))
        assert.equal(matched?.[1].target, expected, pathname)
      }
      assert.equal(proxy['/ws'].target, expected, scenario)
      assert.equal(proxy['/api'].ws, true)
    }
  }

  await check('only-desktop-is-running', 'http://127.0.0.1:42422')
  fs.writeFileSync(path.join(fixture, 'admin-api.port'), '42429')
  await check('web-port-was-reassigned', 'http://127.0.0.1:42429')
  process.env.ADMIN_API_PORT = '42431'
  await check('explicit-web-port', 'http://127.0.0.1:42431')
  process.env.VITE_API_BASE = 'https://web.example.test'
  await check('explicit-upstream', 'https://web.example.test')
})

test('retired admin-only panels and metrics cannot be resolved through production aliases', () => {
  const xc = path.resolve(adminRoot, '..')
  for (const file of [
    'admin-console/src/components/admin/EntitlementFastLanePanel.vue',
    'admin-console/src/utils/marketOverviewMetrics.ts',
    'frontend/src/utils/marketOverviewMetrics.test.ts',
  ]) {
    assert.equal(fs.existsSync(path.join(xc, file)), false, file)
  }
  for (const file of ['admin-console/vite.config.js', 'frontend/vite.shared-alias.js', 'frontend/vitest.config.js']) {
    assert.doesNotMatch(fs.readFileSync(path.join(xc, file), 'utf8'), /marketOverviewMetrics|EntitlementFastLanePanel/, file)
  }
  const client = fs.readFileSync(path.join(xc, 'admin-console/src/api/xcmaxAdmin.ts'), 'utf8')
  assert.doesNotMatch(client, /EntitlementFastLane|entitlement-fast-lane/)
  for (const file of ['admin-console/src/components/admin/MarketOverviewPanel.vue', 'frontend/src/views/AdminEntitlementsView.vue', 'admin-console/src/api/xcmaxAdmin.ts']) {
    assert.equal(fs.existsSync(path.join(xc, file)), true, file)
  }
})
