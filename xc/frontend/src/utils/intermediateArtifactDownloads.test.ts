import { describe, expect, it } from 'vitest'
import { readAgentArtifactDownloads, readDraftArtifactDownloads, readIntermediateArtifactDownloads } from './agentArtifactDownloads'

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


describe('approved draft version projection', () => {
  const first = { ...row, name: '履约说明.docx', artifact_type: 'office_document',
    publication_status: 'draft', version: 1, previous_version: null }
  const prior = { run_id: first.run_id, artifact_id: first.artifact_id, sha256: first.metadata.sha256 }
  const second = { ...first, artifact_id: 'file2', uri: '/api/agent/runs/child/artifacts/file2',
    metadata: { sha256: 'b'.repeat(64) }, version: 2, previous_version: prior }

  it('keeps two distinct versions with the same name, without counting them as verified delivery', () => {
    expect(readDraftArtifactDownloads([first, first, second])).toEqual([first, second])
    expect(readAgentArtifactDownloads([first, second])).toEqual([])
    expect(readIntermediateArtifactDownloads([first, second])).toEqual([])
  })

  it('rejects unapproved, unbound, malformed, or self-referencing versions', () => {
    expect(readDraftArtifactDownloads([
      row, { ...first, publication_status: 'accepted' }, { ...first, metadata: {} },
      { ...first, artifact_type: 'file' }, { ...first, previous_version: undefined },
      { ...first, previous_version: prior }, { ...first, version: 0 }, { ...first, name: '' },
      { ...second, version: '2' }, { ...second, previous_version: null },
      { ...second, previous_version: { ...prior, sha256: 'wrong' } },
      { ...second, previous_version: { ...prior, artifact_id: 'file2' } },
      { ...second, uri: first.uri },
    ])).toEqual([])
  })
})
