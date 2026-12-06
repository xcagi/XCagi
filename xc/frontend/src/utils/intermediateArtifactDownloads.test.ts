import { describe, expect, it } from 'vitest'
import { readIntermediateArtifactDownloads } from './agentArtifactDownloads'

const row = {
  run_id: 'child', artifact_id: 'file1', name: 'report.xlsx', artifact_type: 'file',
  uri: '/api/agent/runs/child/artifacts/file1', metadata: { sha256: 'a'.repeat(64) },
}
describe('intermediate artifact download projection', () => {
  it('deduplicates verified child receipts and keeps the original child URI', () => {
    expect(readIntermediateArtifactDownloads([row, row])).toEqual([row])
  })
  it('rejects missing digests, unbound paths and cross-run URLs', () => {
    expect(readIntermediateArtifactDownloads([
      { ...row, metadata: {} },
      { ...row, uri: '/api/agent/runs/other/artifacts/file1' },
      { ...row, uri: '/tmp/private.xlsx' },
    ])).toEqual([])
  })
})
