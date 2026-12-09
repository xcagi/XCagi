import { describe, expect, it } from 'vitest'
import { ref } from 'vue'
import type { Node, Edge } from '@vue-flow/core'
import { createDutyRosterLayout } from '../../admin-console/src/components/workflow/dutyRoster/dutyRosterLayout'
import { NODE_W, NODE_H, DEPT_OUTER_COLS } from '../../admin-console/src/components/workflow/dutyRoster/dutyRosterConstants'
import { DEPARTMENT_ORDER } from '../src/domain/yuangonDutyRoster'

describe('employee graph readability', () => {
  it('fits six departments into two columns, sizes small groups, and separates cards', () => {
    const nodes = ref<Node[]>([])
    const edges = ref<Edge[]>([])
    const raw: Node[] = []
    for (const [index, dept] of DEPARTMENT_ORDER.entries()) {
      const group = 'dept-' + dept
      raw.push({ id: group, type: 'group', position: { x: 0, y: 0 } })
      for (let i = 0; i < (index === 1 ? 1 : 4); i++) {
        raw.push({ id: group + ':' + i, parentNode: group, position: { x: 0, y: 0 } })
      }
    }
    const relation: Edge = { id: 'collaboration', source: raw[1].id, target: raw[2].id, label: '协作' }
    createDutyRosterLayout(nodes, edges).applyDepartmentLayout(raw, [relation])
    const groups = nodes.value.filter(n => n.type === 'group')
    expect(DEPT_OUTER_COLS).toBe(2)
    expect(groups).toHaveLength(6)
    expect(new Set(groups.map(n => n.position.y)).size).toBe(3)
    expect(parseFloat(String((groups[1].style as Record<string, string>).width))).toBeLessThan(NODE_W * 2)
    const children = nodes.value.filter(n => n.parentNode === groups[0].id)
    expect(children[1].position.x - children[0].position.x).toBeGreaterThanOrEqual(NODE_W + 28)
    expect(children[2].position.y - children[0].position.y).toBeGreaterThanOrEqual(NODE_H + 28)
    expect(children.every(n => n.zIndex === 2)).toBe(true)
    expect(edges.value).toEqual([relation])
  })
})
