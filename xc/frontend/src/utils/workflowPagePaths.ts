import { readWorkflowVizModPagesEnabled, workflowVisualizationModPath } from '@/constants/workflowEmployeeMods'

export function useWorkflowModPages(): boolean {
  return readWorkflowVizModPagesEnabled()
}

export function resolveWorkflowPageRedirectForRouteName(routeName: string): string | null {
  if (routeName !== 'workflow-visualization' || !useWorkflowModPages()) return null
  return workflowVisualizationModPath()
}
