import { describe, expect, it } from 'vitest'
import { retired_employee_ids } from '../../../config/duty_roster.json'
import architect from '../../../mods_admin/_employees/top-architect/manifest.json'
import {
  ALL_PLANNED_YUANGON_PKG_IDS,
  MANAGEMENT_SKILL_OWNERS,
  YUANGON_AREAS,
  YUANGON_PKG_ROLE_LABELS,
  SIX_LINE_DEPARTMENTS,
  DEPARTMENT_ORDER,
  DEPARTMENT_COLORS,
  CRAFT_SUBZONE_ID,
} from './yuangonDutyRoster'

describe('yuangonDutyRoster', () => {
  it('aggregates all planned pkg ids from areas', () => {
    const fromAreas = new Set(Object.values(YUANGON_AREAS).flatMap((a) => a.ids))
    expect(ALL_PLANNED_YUANGON_PKG_IDS).toEqual(fromAreas)
    expect(fromAreas.size).toBe(12)
    expect(fromAreas.has('top-architect')).toBe(true)
  })

  it('keeps all retired identities as skills of active employees', () => {
    expect(retired_employee_ids).toHaveLength(43)
    expect(new Set(Object.keys(MANAGEMENT_SKILL_OWNERS))).toEqual(new Set(retired_employee_ids))
    for (const [skill, owner] of Object.entries(MANAGEMENT_SKILL_OWNERS)) {
      expect(ALL_PLANNED_YUANGON_PKG_IDS.has(skill)).toBe(false)
      expect(ALL_PLANNED_YUANGON_PKG_IDS.has(owner)).toBe(true)
      expect(YUANGON_PKG_ROLE_LABELS).not.toHaveProperty(skill)
    }
    expect(MANAGEMENT_SKILL_OWNERS['fhd-core-maintainer']).toBe('top-architect')
  })

  it('has role labels for known pkg ids', () => {
    expect(YUANGON_PKG_ROLE_LABELS['top-architect']).toBe(architect.name)
    expect(YUANGON_PKG_ROLE_LABELS['intake-dispatcher']).toBeTruthy()
  })

  it('defines six-line departments', () => {
    expect(Object.keys(SIX_LINE_DEPARTMENTS)).toEqual(expect.arrayContaining(DEPARTMENT_ORDER))
    expect(SIX_LINE_DEPARTMENTS.prod_mod.subzones[CRAFT_SUBZONE_ID].ids).toEqual([
      'intake-dispatcher', 'top-architect', 'test-qa-runner',
      'deploy-release-officer', 'daily-orchestrator',
    ])
  })

  it('assigns department colors', () => {
    for (const id of DEPARTMENT_ORDER) {
      expect(DEPARTMENT_COLORS[id]).toMatch(/^#/)
    }
  })
})
