import { ALL_PLANNED_YUANGON_PKG_IDS, MANAGEMENT_SKILL_OWNERS } from '../domain/yuangonDutyRoster'

export function isPlannedDutyRosterPkgId(pkgId: string): boolean {
  return ALL_PLANNED_YUANGON_PKG_IDS.has(pkgId.trim().toLowerCase())
}

// Retired duties became skills of existing employees. Never offer their old IDs as direct chat targets.
export function isRestrictedWorkbenchEmployee(pkgId: string): boolean {
  const id = String(pkgId ?? '').trim().toLowerCase()
  return ALL_PLANNED_YUANGON_PKG_IDS.has(id) || Object.prototype.hasOwnProperty.call(MANAGEMENT_SKILL_OWNERS, id)
}

export function filterOutPlannedDutyEmployees<T extends { id?: string }>(rows: T[]): T[] {
  return rows.filter((row) => !isRestrictedWorkbenchEmployee(row.id ?? ''))
}
