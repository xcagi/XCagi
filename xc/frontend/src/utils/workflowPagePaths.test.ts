import { describe, expect, it, afterEach } from 'vitest'
import { resolveWorkflowPageRedirectForRouteName, useWorkflowModPages } from './workflowPagePaths'

const LS = 'xcagi_workflow_viz_mod_pages_enabled'

describe('workflowPagePaths', () => {
  afterEach(() => {
    localStorage.removeItem(LS)
  })

  it('keeps host route when facade off', () => {
    expect(useWorkflowModPages()).toBe(false)
    expect(resolveWorkflowPageRedirectForRouteName('workflow-visualization')).toBeNull()
  })

  it('maps workflow-visualization to mod path when facade on', () => {
    localStorage.setItem(LS, '1')
    expect(useWorkflowModPages()).toBe(true)
    expect(resolveWorkflowPageRedirectForRouteName('workflow-visualization')).toBe(
      '/mod/xcagi-workflow-visualization-bridge/workflow-visualization',
    )
  })
  it('rejects unrelated and inherited property names even when the facade is on', () => {
    localStorage.setItem(LS, '1')
    for (const name of ['chat', 'constructor', 'toString', '__proto__', '']) {
      expect(resolveWorkflowPageRedirectForRouteName(name)).toBeNull()
    }
  })
})
