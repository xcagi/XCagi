import { describe, expect, it } from 'vitest'
import { buildChatExcelWorkflowSteps } from './buildChatExcelWorkflowTour'
import { TUTORIAL_DEPT_EMPLOYEE_SAMPLE_XLSX, TUTORIAL_SAMPLE_NAME_PREFIX } from '@/constants/tutorialSamples'

describe('buildChatExcelWorkflowSteps', () => {
  it('covers dialogue, excel import, verify and cleanup', () => {
    const steps = buildChatExcelWorkflowSteps()
    const ids = steps.map((s) => s.id)
    expect(ids[0]).toBe('chat-dialogue-basics')
    expect(ids).toContain('tutorial-excel-upload')
    expect(steps[ids.indexOf('tutorial-excel-upload')].targetSelector).toContain('toolbar-excel-analyze')
    expect(ids).toContain('tutorial-excel-import-customers')
    expect(ids).toContain('tutorial-cleanup-departments')
    expect(ids[ids.length - 1]).toBe('tutorial-excel-flow-complete')
    const sampleStep = steps.find((s) => s.id === 'tutorial-excel-sample')
    expect(sampleStep?.description).toContain(TUTORIAL_DEPT_EMPLOYEE_SAMPLE_XLSX)
    expect(sampleStep?.description).toContain(TUTORIAL_SAMPLE_NAME_PREFIX)
  })
  it('guides both imports through preview and the original task without requesting a legacy token', () => {
    const steps = buildChatExcelWorkflowSteps()
    const customers = steps.find((s) => s.id === 'tutorial-excel-import-customers')?.description
    const products = steps.find((s) => s.id === 'tutorial-excel-import-products')?.description
    expect(customers).toContain('预演导入数据库，类型客户')
    expect(customers).toContain('不再需要旧版 DB 写入令牌')
    expect(customers).toContain('勿重复发起导入')
    expect(products).toContain('预演导入数据库，类型产品')
    expect(products).toContain('继续原导入任务')
    for (const description of [customers, products]) {
      expect(description).not.toContain('确认导入')
      expect(description).not.toContain('输入 DB 写入授权')
    }
  })
})
