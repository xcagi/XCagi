import { expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-pms/frontend/runtime/index.js'
import contract from '../../mods/system/xcagi-pms/config/business.json'

const project = {
  code: 'P1', stage: 1, status: 'active', revision: 2,
  data: { name: '门店升级', manager: '陈经理', start_on: '2026-12-01', due_on: '2026-12-31' },
}
const milestone = {
  code: 'M1', stage: 0, status: 'planned', revision: 1,
  data: { project_id: 'P1', title: '现场签收', owner: '李主管', due_on: '2026-12-15', acceptance_criteria: '签收回执' },
}

function setup(request) {
  const root = document.createElement('div')
  const unmount = mount(root, { request, signal: new AbortController().signal })
  const findButton = text => [...root.querySelectorAll('button')].find(node => node.textContent === text)
  return { root, unmount, findButton }
}

it('drills into a project, saves a milestone, and keeps its status on revision conflicts', async () => {
  let saved = false
  const request = vi.fn(async (path, init = {}) => {
    if (path === '/workspace') return Response.json({ ...contract, can_edit: true })
    if (path === '/workspace/projects') return Response.json({ records: [project] })
    if (path === '/workspace/milestones?ref_field=project_id&ref_code=P1') {
      return Response.json({ records: saved ? [milestone] : [] })
    }
    if (path === '/workspace/milestones' && init.method === 'POST') {
      expect(JSON.parse(init.body)).toEqual({ code: milestone.code, data: milestone.data })
      saved = true
      return Response.json(milestone)
    }
    if (path === '/workspace/milestones/M1/advance' && init.method === 'PATCH') {
      expect(JSON.parse(init.body)).toEqual({ revision: 1 })
      return Response.json({ detail: '记录版本已变更，请刷新' }, { status: 409 })
    }
    throw Error(path)
  })
  const { root, unmount, findButton } = setup(request)
  try {
    await vi.waitFor(() => expect(root.textContent).toContain('门店升级'))
    findButton('查看' + contract.entities.find(entity => entity.id === 'milestones').label).click()
    await vi.waitFor(() => expect(root.querySelector('[name="project_id"]')?.value).toBe('P1'))
    await vi.waitFor(() => expect(root.querySelector('fieldset').disabled).toBe(false))
    const editor = root.querySelector('form')
    for (const [key, value] of Object.entries({ code: milestone.code, ...milestone.data })) {
      editor.elements.namedItem(key).value = value
    }
    editor.dispatchEvent(new Event('submit', { cancelable: true }))
    await vi.waitFor(() => expect(root.querySelector('tbody')?.textContent ?? root.textContent).toContain('现场签收'))
    findButton('转为进行中').click()
    await vi.waitFor(() => expect(root.querySelector('[role="status"]').textContent).toBe('记录版本已变更，请刷新'))
    expect(root.querySelector('tbody').textContent).toContain('已计划')
  } finally {
    unmount()
    expect(root.childElementCount).toBe(0)
  }
})

it('lets a read-only member inspect signed evidence without edit or verification controls', async () => {
  const receipt = {
    code: 'R1', stage: 1, status: 'verified', revision: 2,
    data: { task_id: 'T1', title: '门店签收', evidence_ref: 'SIGNED-001' },
    verification: { verified_by: 27, verified_at: '2026-12-10T09:30:00+00:00' },
  }
  const request = vi.fn(async path => {
    if (path === '/workspace') return Response.json({ ...contract, can_edit: false })
    return Response.json({ records: path.endsWith('/acceptances') ? [receipt] : [project] })
  })
  const { root, unmount, findButton } = setup(request)
  try {
    await vi.waitFor(() => expect(root.textContent).toContain('门店升级'))
    expect(root.querySelector('input[name="code"]')).toBeNull()
    expect(root.querySelector('tbody').textContent).not.toContain('转为')
    findButton(contract.entities.find(entity => entity.id === 'acceptances').label).click()
    await vi.waitFor(() => expect(root.querySelector('tbody')?.textContent).toContain('SIGNED-001'))
    expect(root.textContent).toContain('已核验')
    expect(root.textContent).toContain('27')
    expect(root.textContent).toContain('2026-12-10T09:30')
  } finally {
    unmount()
  }
})

it('shows project-level overdue counts and refreshes an empty plan without loading every task', async () => {
  let reads = 0
  const request = vi.fn(async path => {
    if (path === '/workspace') return Response.json({ ...contract, can_edit: false })
    if (path === '/workspace/projects') return Response.json({ records: [project] })
    expect(path).toBe('/workspace/projects/P1/progress')
    reads++
    const empty = { total: 0, completed: 0, overdue: 0 }
    return Response.json({
      as_of: '2026-12-15', milestones: reads === 1 ? empty : { total: 2, completed: 1, overdue: 0 },
      tasks: reads === 1 ? empty : { total: 5, completed: 2, overdue: 3 },
    })
  })
  const { root, unmount, findButton } = setup(request)
  try {
    await vi.waitFor(() => expect(findButton('查看进度')).toBeDefined())
    findButton('查看进度').click()
    await vi.waitFor(() => expect(root.textContent).toContain('尚未登记里程碑或任务'))
    findButton('刷新进度').click()
    await vi.waitFor(() => {
      const last = root.querySelector('.pms-progress tbody tr:last-child')
      expect([...last.cells].map(cell => cell.textContent)).toEqual(['任务', '5', '2', '3'])
    })
    expect(root.textContent).toContain('统计日期 2026-12-15')
    expect(root.textContent).not.toContain('尚未登记里程碑或任务')
  } finally {
    unmount()
  }
})

it('keeps the parent and ID fixed, submits changed plan fields only, and preserves edits on conflict until cancelled', async () => {
  const request = vi.fn(async (path, init = {}) => {
    if (path === '/workspace') return Response.json({ ...contract, can_edit: true })
    if (path === '/workspace/projects') return Response.json({ records: [project] })
    if (path === '/workspace/milestones') return Response.json({ records: [milestone] })
    if (path === '/workspace/milestones/M1/plan-history?after=0') {
      return Response.json({ changes: [{ revision: 1, changed_by: 7, changed_at: '2026-12-12', before: { owner: '小李' }, after: { owner: '李主管' } }], next_after: null })
    }
    expect(path).toBe('/workspace/milestones/M1/plan')
    expect(init.method).toBe('PATCH')
    expect(JSON.parse(init.body)).toEqual({ revision: 1, changes: { owner: '黄经理' } })
    return Response.json({ detail: '记录版本已变更，请刷新' }, { status: 409 })
  })
  const { root, unmount, findButton } = setup(request)
  try {
    await vi.waitFor(() => expect(root.textContent).toContain('门店升级'))
    findButton('里程碑').click()
    await vi.waitFor(() => expect(root.textContent).toContain('现场签收'))
    const history = root.querySelector('details')
    history.open = true
    await vi.waitFor(() => expect(history.textContent).toContain('小李 → 李主管'))
    findButton('编辑计划').click()
    const form = root.querySelector('.pms-editor')
    expect(form.elements.namedItem('code').readOnly).toBe(true)
    expect(form.elements.namedItem('project_id').readOnly).toBe(true)
    expect(form.elements.namedItem('project_id').value).toBe('P1')
    form.elements.namedItem('owner').value = '黄经理'
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await vi.waitFor(() => expect(root.textContent).toContain('记录版本已变更，请刷新'))
    expect(form.elements.namedItem('owner').value).toBe('黄经理')
    findButton('取消修改').click()
    expect(findButton('保存里程碑')).toBeDefined()
    expect(root.querySelector('.pms-editor [name="code"]').value).toBe('')
    expect(request.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1)
  } finally {
    unmount()
  }
})
