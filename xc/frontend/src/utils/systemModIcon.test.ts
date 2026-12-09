import { describe, expect, it } from 'vitest'
import { systemModIconUrl } from './systemModIcon'

const systemIds = ["attendance-industry","xcagi-bi","xcagi-crm-after-sales","xcagi-crm-sales-planning","xcagi-crm","xcagi-fms","xcagi-hrm","xcagi-mes","xcagi-oa","xcagi-pms","xcagi-qms","xcagi-scm","xcagi-tms","xcagi-wms"]
describe('system MOD market icons', () => {
  it('resolves every public system MOD by exact package ID to a distinct asset', () => {
    const urls = systemIds.map(pkg_id => systemModIconUrl({ id: 1, pkg_id, artifact: 'mod' }))
    expect(urls.every(Boolean)).toBe(true)
    expect(new Set(urls).size).toBe(systemIds.length)
    expect(systemModIconUrl({ id: 'xcagi-wms' })).toBe(urls[systemIds.indexOf('xcagi-wms')])
  })
  it('does not assign system icons to employees, numeric sale IDs or unrelated packages', () => {
    expect(systemModIconUrl({ pkg_id: 'xcagi-wms', artifact: 'employee_pack' })).toBe('')
    expect(systemModIconUrl({ id: 123 })).toBe('')
    expect(systemModIconUrl({ id: 'xcagi-wms', pkg_id: 'unknown' })).toBe('')
    expect(systemModIconUrl({ pkg_id: 'xcagi-wms-extra' })).toBe('')
  })
})
