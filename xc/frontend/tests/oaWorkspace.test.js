import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { appendFileSync, cpSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { mount } from '../../mods/system/xcagi-oa/frontend/runtime/index.js'

const ok = (data, rest = {}) => Response.json({ success: true, data, ...rest })
const route = business_type => ({ id: 9, flow_key: business_type + '-review', flow_name: '主管审批', business_type })
let root, dispose, controller
beforeEach(() => {
  root = document.createElement('div')
  document.body.append(root)
  controller = new AbortController()
})
afterEach(() => { controller.abort(); dispose?.(); root.remove() })
function start(request) {
  dispose = mount(root, { signal: controller.signal, request })
}
function set(name, value, event = 'input') {
  const control = root.querySelector('[name="' + name + '"]')
  control.value = value
  control.dispatchEvent(new Event(event, { bubbles: true }))
}
function btn(label) {
  return [...root.querySelectorAll('button')].find(el => el.textContent.trim() === label)
}
function submitLeave() {
  set('title', '年假调休')
  set('description', '照顾家人')
  set('leave_type', '年假')
  set('start_date', '2026-12-10')
  set('end_date', '2026-12-12')
  btn('提交申请').click()
}

it.each(['xcagi-crm', 'xcagi-crm-after-sales', 'xcagi-crm-sales-planning', 'xcagi-oa'])(
  'rebuilds %s byte-for-byte after source relocation and a change of working directory', modId => {
    const host = resolve(process.cwd(), '..')
    const builder = join(host, 'scripts/dev/build-runtime-mod-frontend.mjs')
    const original = join(host, 'mods/system', modId)
    const expected = new Map(readdirSync(join(original, 'frontend/runtime')).map(name =>
      [name, readFileSync(join(original, 'frontend/runtime', name))]))
    const temporary = mkdtempSync(join(tmpdir(), 'runtime-build-regression-'))
    const compile = (source, cwd) => {
      const built = spawnSync(process.execPath, [builder, source], { cwd, encoding: 'utf8' })
      expect(built.status, built.stderr).toBe(0)
      return JSON.parse(built.stdout)
    }
    try {
      for (const layer of ['', 'system']) {
        const source = join(temporary, 'xc/mods', layer, modId)
        cpSync(original, source, { recursive: true })
        for (const cwd of [dirname(host), temporary]) {
          rmSync(join(source, 'frontend/runtime'), { recursive: true, force: true })
          const built = compile(source, cwd)
          expect(built.outputs.sort()).toEqual([...expected.keys()].map(name => `frontend/runtime/${name}`).sort())
          for (const [name, bytes] of expected) {
            expect(readFileSync(join(source, 'frontend/runtime', name)).equals(bytes), name).toBe(true)
          }
        }
        if (modId === 'xcagi-oa') {
          appendFileSync(join(source, 'frontend/src/fields.js'), '\nexport const sourceChange = "relocated-source-change"\n')
          appendFileSync(join(source, 'frontend/src/index.js'), '\nexport { sourceChange } from "./fields"\n')
          compile(source, temporary)
          expect(readFileSync(join(source, 'frontend/runtime/index.js'), 'utf8')).toContain('relocated-source-change')
        }
      }
    } finally {
      rmSync(temporary, { recursive: true, force: true })
    }
  }, 30_000,
)

describe('installed OA workspace', () => {
  it('keeps the same request key after a lost acknowledgement, preserves the form and opens the receipt', async () => {
    const submissions = []
    const row = { ...route('oa_leave'), id: 12, title: '年假调休', request_no: 'APR-123', status: 'pending' }
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/flows?')) return ok([route('oa_leave')])
      if (path === '/requests' && init.method === 'POST') {
        submissions.push(JSON.parse(init.body))
        if (submissions.length === 1) throw Error('connection reset')
        return ok(row)
      }
      if (path.startsWith('/requests?queue=initiated')) return ok([row], { pagination: { total: 1 } })
      if (path === '/requests/12') return ok({ ...row, can_withdraw: true, records: [] })
      throw Error(path)
    })
    start(request)
    await vi.waitFor(() => expect(btn('提交申请').disabled).toBe(false))
    submitLeave()
    await vi.waitFor(() => expect(root.textContent).toContain('暂未收到办理回执'))
    btn('我的申请').click()
    btn('发起申请').click()
    expect(root.querySelector('[name=title]').value).toBe('年假调休')
    btn('提交申请').click()
    await vi.waitFor(() => expect(root.textContent).toContain('已提交申请 APR-123'))
    expect(submissions).toHaveLength(2)
    expect(submissions[0]).toEqual(submissions[1])
    expect(submissions[0].business_data).toEqual({ leave_type: '年假', start_date: '2026-12-10', end_date: '2026-12-12' })
    expect(submissions[0].idempotency_key.length).toBeGreaterThan(15)
    btn('查看已提交申请').click()
    await vi.waitFor(() => expect(btn('撤回申请')).toBeTruthy())
    expect(btn('同意申请')).toBeUndefined()
  })

  it('ignores an older flow response after switching forms and keeps an unconfigured form closed', async () => {
    let resolveLeave
    start(async path => {
      if (path.endsWith('oa_leave')) return new Promise(resolve => { resolveLeave = resolve })
      if (path.endsWith('oa_travel')) return ok([route('oa_travel')])
      if (path.endsWith('oa_expense')) return ok([])
      throw Error(path)
    })
    set('business_type', 'oa_travel', 'change')
    await vi.waitFor(() => expect(root.querySelector('[name=flow_key]').value).toBe('oa_travel-review'))
    resolveLeave(ok([route('oa_leave')]))
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(root.querySelector('[name=flow_key]').value).toBe('oa_travel-review')
    set('business_type', 'oa_expense', 'change')
    await vi.waitFor(() => expect(root.textContent).toContain('请由企业管理员'))
    expect(btn('提交申请').disabled).toBe(true)
    expect(root.querySelector('details')).toBeNull()
  })

  it('deactivates the selected flow only after confirmation and refreshes the enabled options', async () => {
    let enabled = true
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/flows?')) return ok(enabled ? [route('oa_leave')] : [], { can_configure: true })
      if (path === '/reviewers') return ok([{ id: 5, name: '王主管' }])
      if (path === '/flows/9/active') {
        expect(init.method).toBe('PATCH')
        expect(JSON.parse(init.body)).toEqual({ is_active: false })
        enabled = false
        return ok(null, { is_active: false })
      }
      throw Error(path)
    })
    start(request)
    await vi.waitFor(() => expect(root.querySelector('summary')).toBeTruthy())
    root.querySelector('details').open = true
    btn('停用所选流程').click()
    expect(root.textContent).toContain('仅影响新申请')
    btn('取消').click()
    expect(enabled).toBe(true)
    btn('停用所选流程').click()
    btn('确认停用').click()
    await vi.waitFor(() => expect(root.textContent).toContain('尚未配置'))
    expect(btn('提交申请').disabled).toBe(true)
  })
})
