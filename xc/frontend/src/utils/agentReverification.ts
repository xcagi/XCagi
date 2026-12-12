import type { AgentRunResponse, AgentVerificationReport } from '@/api/agentRuns'
import { runHasUncertainReceipt } from '@/utils/agentRunExecution'

export function verificationAccepted(report: AgentVerificationReport | null): boolean {
  return report?.protocol === 'xcagi.result-verification.v1' && report.accepted === true &&
    ['verified', 'not_required'].includes(report.status) && Array.isArray(report.steps) &&
    report.steps.length > 0 && report.steps.every(step => step && step.accepted !== false &&
      (step.status === 'verified' || step.status === 'not_required')) &&
    (report.status === 'verified') === report.steps.some(step => step.status === 'verified')
}

// A successful HTTP request can still describe an inconclusive readback.
// The server rechecks existing calls in the original run, without replacing them.
export function readReverification(
  response: AgentRunResponse,
  runId: string,
  original: AgentVerificationReport | null,
): AgentVerificationReport {
  const { data, verification: report } = response
  if (response.success !== true || data?.run_id !== runId || typeof data.status !== 'string' || !data.status.trim() ||
      data.outcome_uncertain === true || runHasUncertainReceipt(data) ||
      !report || typeof report.accepted !== 'boolean' || !Array.isArray(report.steps)) {
    throw new Error('verification_unconfirmed')
  }
  if (!report.accepted) return report
  if (!verificationAccepted(report) || !original?.steps?.length || report.steps.length !== original.steps.length) {
    throw new Error('verification_inconsistent')
  }

  const unmatched = [...report.steps]
  for (const step of original.steps) {
    const index = unmatched.findIndex(returned =>
      returned.call_id === step.call_id && returned.contract_sha256 === step.contract_sha256 &&
      returned.output_sha256 === step.output_sha256 &&
      returned.step_id === step.step_id && returned.node_id === step.node_id)
    if (index < 0) throw new Error('verification_binding_changed')
    unmatched.splice(index, 1)
  }
  return report
}
