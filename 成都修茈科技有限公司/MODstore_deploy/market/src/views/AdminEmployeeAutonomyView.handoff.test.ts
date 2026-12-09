import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '../stores/auth'
import AdminEmployeeAutonomyView from './AdminEmployeeAutonomyView.vue'

enableAutoUnmount(afterEach)

const handoff = {
  ok: false,
  status: 'awaiting_host',
  suggestion_id: 7,
  employee_id: 'employee-interview-assistant',
  management_skill_id: 'employee-pack-curator',
  candidate_sha256: 'a'.repeat(64),
  source_record: { approved_by_user_id: 11 },
  host_task_fields: {
    task_id: 'original-candidate-7',
    tool_id: 'employee',
    action: 'execute',
    params: {
      employee_id: 'employee-interview-assistant',
      task: '审计原候选包',
      input: { management_skill_id: 'employee-pack-curator', action: 'audit_manifest' },
    },
    runtime_context: { source: 'admin_employee_workspace' },
  },
}

let suggestionStatus: 'pending' | 'awaiting_host'
let invalidOriginal: boolean
let requests: Array<{ path: string; method: string; body: unknown }>
let pinia: ReturnType<typeof createPinia>

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status,
  headers: { 'Content-Type': 'application/json' },
})

beforeEach(() => {
  suggestionStatus = 'pending'
  invalidOriginal = false
  requests = []
  localStorage.clear()
  localStorage.setItem('modstore_token', 'fixture-admin-token')
  pinia = createPinia()
  setActivePinia(pinia)
  useAuthStore(pinia).user = { id: 11, username: 'fixture-admin', is_admin: true }
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'https://store.test').pathname
    const method = init?.method || 'GET'
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null
    requests.push({ path, method, body })
    expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer fixture-admin-token')
    if (path.endsWith('/suggestions/7/approve')) {
      expect(body).toEqual({ dispatch_now: true })
      suggestionStatus = 'awaiting_host'
      return response(handoff, 202)
    }
    if (path.endsWith('/suggestions/batch-review')) {
      expect(body).toMatchObject({ ids: [7], action: 'approve', dispatch_now: true })
      suggestionStatus = 'awaiting_host'
      return response({ success: 0, failed: 0, pending_count: 1, handoffs: [handoff] })
    }
    if (path.endsWith('/suggestions/7/handoff')) {
      return invalidOriginal
        ? response({ detail: 'curator_handoff_unverified' }, 409)
        : response(handoff)
    }
    if (path.endsWith('/suggestions')) return response({ items: [{
      id: 7, status: suggestionStatus, kind: 'evolution', summary: '原候选审计',
    }] })
    if (path.endsWith('/dashboard')) return response({ counts: {} })
    if (path.endsWith('/brief-tasks') || path.endsWith('/collab/threads')) return response({ items: [] })
    throw new Error(`unexpected request ${method} ${path}`)
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

const mountView = () => mount(AdminEmployeeAutonomyView, {
  global: { plugins: [pinia], stubs: { RouterLink: { template: '<a><slot /></a>' } } },
})

describe('evolution management handoff through the original HTTP wrapper', () => {
  it('keeps a 202 ok=false receipt pending and displays its original task fields', async () => {
    const wrapper = mountView()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '批准')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已批准，等待主机接收/执行')
    expect(wrapper.text()).not.toContain('已批准并分发')
    expect(wrapper.text()).toContain('原审批人 #11')
    const textarea = wrapper.get<HTMLTextAreaElement>('textarea[aria-label="管理端派工内容"]')
    expect(textarea.element.readOnly).toBe(true)
    expect(JSON.parse(textarea.element.value)).toEqual(handoff.host_task_fields)
    expect(requests.filter((request) => request.path.endsWith('/approve'))).toHaveLength(1)
    expect(requests.some((request) => request.path === '/api/agent/tasks')).toBe(false)
  })

  it('reads original pending material after reload and clears it if verification later fails', async () => {
    suggestionStatus = 'awaiting_host'
    const wrapper = mountView()
    await flushPromises()
    const view = () => wrapper.findAll('button').find((button) => button.text() === '查看交接')!
    await view().trigger('click')
    await flushPromises()
    expect(JSON.parse(wrapper.get<HTMLTextAreaElement>('textarea[aria-label="管理端派工内容"]').element.value))
      .toEqual(handoff.host_task_fields)
    expect(requests.filter((request) => request.method !== 'GET')).toEqual([])
    invalidOriginal = true
    await view().trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('curator_handoff_unverified')
    expect(wrapper.find('textarea[aria-label="管理端派工内容"]').exists()).toBe(false)
  })

  it('keeps batch waiting items out of the success count', async () => {
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper.findAll('button').find((button) => button.text() === '批量批准')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已处理 0，等待主机接收/执行 1，失败 0')
    expect(wrapper.text()).not.toContain('批量批准完成')
    expect(wrapper.find('textarea[aria-label="管理端派工内容"]').exists()).toBe(true)
  })
})
