import { describe, expect, it } from 'vitest'
import type { AgentTaskSummary } from '@/api/agentRuns'
import { employeeIdOfTask, employeeTaskSnapshot, groupTasksByEmployee, taskEmployeeIds, tasksForEmployee } from './workflowEmployeeTaskState'

const task: AgentTaskSummary = {
  task_id: 't',
  active_run_id: 'r',
  user_id: 'u',
  title: '标签打印',
  source: 'agent',
  task_type: 'employee',
  status: 'running',
  attempt: 1,
  run_count: 1,
}
const input = { empId: 'print', panelTitle: '打印员工', shortName: '打印', enabled: false, stale: false, lastVerifiedAt: 10 }

describe('authoritative employee task projection', () => {
  it('requires an explicit identity and works with lightweight and detailed snapshots', () => {
    expect(employeeIdOfTask(task)).toBe('')
    expect(employeeIdOfTask({ ...task, metadata: { employee_id: 'print' } })).toBe('print')
    expect(employeeIdOfTask({ ...task, metadata: { task_request: { tool_id: 'employee', params: { employee_id: 'print' } } } })).toBe(
      'print',
    )
    expect(
      employeeIdOfTask({
        ...task,
        active_run: {
          run_id: 'r',
          user_id: 'u',
          message: '',
          status: 'running',
          steps: [{ step_id: 's', node_id: 'n', tool_id: 'employee', action: 'execute', params: { employee_id: 'print' } }],
        },
      }),
    ).toBe('print')
    expect(
      employeeIdOfTask({
        ...task,
        title: 'print is working',
        metadata: { task_request: { tool_id: 'customers', params: { employee_id: 'print' } } },
      }),
    ).toBe('')
  })

  it('keeps active work ahead of history and never assigns unrelated tasks', () => {
    const rows = tasksForEmployee(
      [
        { ...task, task_id: 'done', status: 'completed', updated_at: '2026-11-22', metadata: { employee_id: 'print' } },
        { ...task, metadata: { employee_id: 'print' } },
        { ...task, task_id: 'other', metadata: { employee_id: 'other' } },
      ],
      'print',
    )
    expect(rows.map((row) => row.task_id)).toEqual(['t', 'done'])
  })

  it.each([
    ['running', 'working'],
    ['planning', 'reading'],
    ['waiting_user', 'waiting'],
    ['paused', 'waiting'],
    ['failed', 'error'],
    ['unknown', 'error'],
    ['completed', 'done'],
  ])('drives %s animation from the server status rather than percentage', (status, officeState) => {
    const snapshot = employeeTaskSnapshot({
      ...input,
      tasks: [{ ...task, status, progress: { percent: 100 } as AgentTaskSummary['progress'] }],
    })
    expect(snapshot.officeState).toBe(officeState)
    expect(snapshot.taskId).toBe('t')
    expect(snapshot.runId).toBe('r')
  })

  it('keeps uncertain execution and disconnected snapshots out of the completion animation', () => {
    const uncertain = {
      ...task,
      status: 'completed',
      approval_status: 'pending',
      active_run: { run_id: 'r', user_id: 'u', message: '', status: 'completed', final_output: { reconciliation_required: true } },
    }
    expect(employeeTaskSnapshot({ ...input, tasks: [uncertain] })).toMatchObject({
      status: 'unknown',
      stage: '执行结果待核对',
      officeState: 'error',
      visuallyBusy: false,
    })
    expect(employeeTaskSnapshot({ ...input, tasks: [task], stale: true })).toMatchObject({
      officeState: 'offline',
      visuallyBusy: false,
      taskId: 't',
    })
  })

  it('shows each employee’s real step during serial and parallel handoffs', () => {
    const shared = {
      ...task,
      metadata: {
        employee_assignments: [
          { employee_id: 'first', step_id: 'one', status: 'completed' },
          { employee_id: 'second', step_id: 'two', status: 'running' },
        ],
      },
    }
    expect(taskEmployeeIds(shared)).toEqual(['first', 'second'])
    expect(employeeIdOfTask(shared)).toBe('second')
    expect(employeeTaskSnapshot({ ...input, empId: 'first', tasks: [shared] }).officeState).toBe('done')
    expect(employeeTaskSnapshot({ ...input, empId: 'second', tasks: [shared] }).officeState).toBe('working')
    const awaitingApproval = { ...shared, status: 'waiting_user', approval_status: 'pending' }
    expect(employeeTaskSnapshot({ ...input, empId: 'first', tasks: [awaitingApproval] })).toMatchObject({
      status: 'completed', stage: '已完成', officeState: 'done',
    })
    expect(employeeTaskSnapshot({ ...input, empId: 'second', tasks: [awaitingApproval] })).toMatchObject({
      status: 'waiting_user', stage: '等待审批', officeState: 'waiting',
    })
    shared.metadata.employee_assignments[0].status = 'running'
    expect(employeeIdOfTask(shared)).toBe('')
    expect(tasksForEmployee([shared], 'first')).toHaveLength(1)
    expect(tasksForEmployee([shared], 'second')).toHaveLength(1)
    expect(employeeTaskSnapshot({ ...input, empId: 'first', tasks: [{ ...shared, status: 'paused' }] }).officeState).toBe('waiting')
    expect(
      employeeTaskSnapshot({
        ...input,
        empId: 'first',
        tasks: [{ ...shared, status: 'completed', metadata: { ...shared.metadata, reconciliation_required: true } }],
      }).officeState,
    ).toBe('error')
  })
})

describe('current employee task grouping', () => {
  it('preserves explicit assignment fallbacks, deduplication and stable order', () => {
    const rows: AgentTaskSummary[] = [
      { ...task, task_id: 'first', metadata: { employee_ids: ['print', 'print', 'pack'] } },
      { ...task, task_id: 'second', metadata: { task_request: { tool_id: 'employee', params: { pack_id: 'pack' } } } },
      { ...task, task_id: 'unknown', status: 'completed', metadata: { employee_id: 'print', reconciliation_required: true } },
      { ...task, task_id: 'done', status: 'completed', metadata: { employee_id: 'print' } },
      { ...task, task_id: 'unassigned', title: 'print pack' },
      { ...task, task_id: 'foreign', metadata: { employee_id: 'foreign' } },
    ]
    const ids = ['print', 'pack', 'absent', 'print']
    const grouped = groupTasksByEmployee(rows, ids)
    for (const id of ids) expect(grouped.get(id)).toEqual(tasksForEmployee(rows, id))
    expect(grouped.get('print')?.map(row => row.task_id)).toEqual(['first', 'unknown', 'done'])
    expect(grouped.get('pack')?.map(row => row.task_id)).toEqual(['second', 'first'])
    expect(grouped.get('absent')).toEqual([])
    expect(grouped.has('foreign')).toBe(false)
    expect(rows.map(row => row.task_id)).toEqual(['first', 'second', 'unknown', 'done', 'unassigned', 'foreign'])
  })

  it('retains detailed run assignment and uncertain receipt semantics', () => {
    const run = {
      run_id: 'r', user_id: 'u', message: '', status: 'completed',
      final_output: { reconciliation_required: true },
      steps: [{ step_id: 's', node_id: 'n', tool_id: 'employee', action: 'execute', params: { employee_id: 'print' } }],
    }
    const rows: AgentTaskSummary[] = [
      { ...task, task_id: 'uncertain', status: 'completed', active_run: run },
      { ...task, task_id: 'active', metadata: { employee_id: 'print' } },
      { ...task, task_id: 'history', status: 'completed', metadata: { employee_id: 'print' } },
      { ...task, task_id: 'fallback', status: 'completed', runs: [run] },
    ]
    const grouped = groupTasksByEmployee(rows, ['print'])
    expect(grouped.get('print')).toEqual(tasksForEmployee(rows, 'print'))
    expect(grouped.get('print')?.map(row => row.task_id)).toEqual(['active', 'uncertain', 'fallback', 'history'])
  })

  it('rebuilds from a replacement snapshot without retaining old employee results', () => {
    const first = groupTasksByEmployee([{ ...task, metadata: { employee_id: 'print' } }], ['print', 'pack'])
    const next = groupTasksByEmployee([{ ...task, metadata: { employee_id: 'pack' } }], ['pack'])
    expect(first.get('print')).toHaveLength(1)
    expect(next.has('print')).toBe(false)
    expect(next.get('pack')).toHaveLength(1)
    expect(groupTasksByEmployee([], ['pack']).get('pack')).toEqual([])
    expect(groupTasksByEmployee([task], []).size).toBe(0)
  })
})
