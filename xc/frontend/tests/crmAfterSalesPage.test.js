import { describe, expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-crm-after-sales/frontend/runtime/index.js'

function response(body) {
  return { ok: true, json: async () => body }
}

const ticket = {
  id: 5, customer_id: 9, customer_name: '长江设备', subject: '开机故障',
  status: 'resolved', priority: 'urgent', version: 3,
  history: [{ status: 'resolved', note: '更换电源', actor_name: '张工', at: '2026-01-01T10:00:00Z' }],
}

describe('已安装的售后工单页面', () => {
  it('从列表打开工单并保存回访结论、满意度和当前版本', async () => {
    const root = document.createElement('main')
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/tickets?')) return response({data: [ticket], total: 1, can_edit: true})
      if (path === '/tickets/5') return response(ticket)
      if (path === '/tickets/5/actions' && init.method === 'POST') {
        return response({...ticket, status: 'closed', version: 4})
      }
      throw Error(path)
    })
    const unmount = await mount(root, {request, signal: new AbortController().signal})
    await vi.waitFor(() => expect(root.textContent).toContain('开机故障'))
    root.querySelector('td button').click()
    await vi.waitFor(() => expect(root.textContent).toContain('更换电源'))
    const form = root.querySelector('form')
    form.querySelector('textarea').value = '客户已确认恢复使用'
    form.querySelectorAll('select')[1].value = 'satisfied'
    form.dispatchEvent(new Event('submit', {cancelable: true}))
    await vi.waitFor(() => expect(root.querySelector('section').textContent).toContain('已结单'))
    const payload = JSON.parse(request.mock.calls.find(([path]) => path.endsWith('/actions'))[1].body)
    expect(payload).toEqual({expected_version: 3, status: 'closed', note: '客户已确认恢复使用', satisfaction: 'satisfied'})
    unmount()
    expect(root.children).toHaveLength(0)
  })

  it('只读会话仍可查看历史', async () => {
    const root = document.createElement('main')
    const request = async (path) => response(path.startsWith('/tickets?')
      ? {data: [ticket], total: 1, can_edit: false} : ticket)
    await mount(root, {request, signal: new AbortController().signal})
    await vi.waitFor(() => expect(root.textContent).toContain('开机故障'))
    expect([...root.querySelectorAll('button')].find(button => button.textContent === '登记工单').hidden).toBe(true)
    root.querySelector('td button').click()
    await vi.waitFor(() => expect(root.textContent).toContain('更换电源'))
    expect(root.querySelector('form')).toBeNull()
  })
})

it('分层源码重建保留原签名产物的 JS/CSS 字节和源码字符串', async () => {
  const { mkdtempSync, mkdirSync, cpSync, readFileSync, writeFileSync, symlinkSync, rmSync } = await import('node:fs')
  const { tmpdir } = await import('node:os')
  const { resolve, join } = await import('node:path')
  const { execFileSync } = await import('node:child_process')
  const xc = resolve(process.cwd(), '..')
  const repo = mkdtempSync(join(tmpdir(), 'runtime-mod-layout-'))
  try {
    const script = join(repo, 'xc/scripts/dev/build-runtime-mod-frontend.mjs')
    mkdirSync(join(repo, 'xc/scripts/dev'), { recursive: true })
    mkdirSync(join(repo, 'xc/frontend'))
    cpSync(join(xc, 'scripts/dev/build-runtime-mod-frontend.mjs'), script)
    cpSync(join(xc, 'frontend/package.json'), join(repo, 'xc/frontend/package.json'))
    symlinkSync(resolve(xc, 'frontend/node_modules'), join(repo, 'xc/frontend/node_modules'), 'junction')
    const flat = join(repo, 'xc/mods/source-comments')
    mkdirSync(join(flat, 'frontend/src/nested'), { recursive: true })
    writeFileSync(join(flat, 'manifest.json'), JSON.stringify({
      id: 'source-comments', frontend: { runtime: { sdk_version: 1, source: 'frontend/src/index.js', entry: 'frontend/runtime/index.js' } },
    }))
    const literal = '\n// xc/mods/system/source-comments/frontend/src/index.js\n/* xc/mods/system/source-comments/frontend/src/style.css */\n'
    writeFileSync(join(flat, 'frontend/src/index.js'), `import './style.css'; import { value } from './nested/value.js'; export { value }; export const literal = ${JSON.stringify(literal)};`)
    writeFileSync(join(flat, 'frontend/src/nested/value.js'), 'export const value = 7;')
    writeFileSync(join(flat, 'frontend/src/style.css'), '.sample::before { content: "xc/mods/system/source-comments/frontend/src/style.css"; }')
    const build = (mod, cwd = repo) => {
      execFileSync(process.execPath, [script, mod], { cwd, stdio: 'pipe' })
      return ['js', 'css'].map(ext => readFileSync(join(mod, `frontend/runtime/index.${ext}`), 'utf8'))
    }
    const original = build(flat)
    expect(original[0]).toContain('// xc/mods/source-comments/frontend/src/nested/value.js')
    expect(original[1]).toContain('/* xc/mods/source-comments/frontend/src/style.css */')
    for (const layer of ['foundation', 'system', 'industry', 'custom']) {
      const layered = join(repo, 'xc/mods', layer, 'source-comments')
      cpSync(flat, layered, { recursive: true })
      const rebuilt = build(layered, join(repo, 'xc'))
      expect(rebuilt).toEqual(original)
    }
    const tools = join(repo, 'xc/mods/tools/source-comments')
    cpSync(flat, tools, { recursive: true })
    const toolOutput = build(tools)
    expect(toolOutput[0]).toContain('// xc/mods/tools/source-comments/frontend/src/nested/value.js')
    expect(toolOutput[1]).toContain('/* xc/mods/tools/source-comments/frontend/src/style.css */')
    expect(toolOutput[0]).toContain('// xc/mods/system/source-comments/frontend/src/index.js')
    expect(toolOutput[1]).toContain('content: "xc/mods/system/source-comments/frontend/src/style.css"')
  } finally {
    rmSync(repo, { recursive: true, force: true })
  }
}, 20000)
