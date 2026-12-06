import type { FeedbackArtifactVersion } from '@/api/agentRuns'
import { sha256 } from '@noble/hashes/sha2.js'
import { asArray, asRecord, asString } from '@/utils/typeGuards'

export interface AgentArtifactDownload {
  run_id: string
  artifact_id: string
  name: string
  uri: string
  artifact_type: 'file' | 'office_document'
  metadata?: { sha256: string; size_bytes?: number }
}

const artifactIdPattern = /^[A-Za-z0-9_-]{1,160}$/
const sha256Pattern = /^[0-9a-f]{64}$/

export interface DraftArtifactDownload extends AgentArtifactDownload {
  artifact_type: 'office_document'
  metadata: { sha256: string; size_bytes?: number }
  publication_status: 'draft'
  version: number
  previous_version: FeedbackArtifactVersion | null
}

function readFile(row: Record<string, unknown>, expectedRunId?: string): AgentArtifactDownload | undefined {
  const runId = expectedRunId ?? asString(row.run_id)
  const artifactId = asString(row.artifact_id)
  if (row.run_id !== undefined && row.run_id !== runId) return
  if (!artifactIdPattern.test(runId) || !artifactIdPattern.test(artifactId)) return
  if (row.artifact_type !== 'file' && row.artifact_type !== 'office_document') return
  const uri = `/api/agent/runs/${runId}/artifacts/${artifactId}`
  if (row.uri !== uri) return
  const integrity = asRecord(row.metadata)
  if (integrity.run_id !== undefined && integrity.run_id !== runId) return
  const digest = asString(integrity.sha256), size = integrity.size_bytes
  if (integrity.sha256 !== undefined && !sha256Pattern.test(digest)) return
  if (size !== undefined && (typeof size !== 'number' || !Number.isSafeInteger(size) || size < 0)) return
  return { run_id: runId, artifact_id: artifactId, uri,
    artifact_type: row.artifact_type, name: asString(row.name).trim() || '报表.xlsx',
    ...(digest ? { metadata: { sha256: digest, ...(typeof size === 'number' ? { size_bytes: size } : {}) } } : {}) }
}

export function readAgentArtifactDownloads(value: unknown, expectedRunId?: string): AgentArtifactDownload[] {
  const files = new Map<string, AgentArtifactDownload>()
  for (const raw of asArray(value)) {
    const row = asRecord(raw)
    if (row.publication_status === 'draft') continue
    const file = readFile(row, expectedRunId)
    if (file) files.set(file.uri, file)
  }
  return [...files.values()]
}

function readPriorVersion(value: unknown): FeedbackArtifactVersion | undefined {
  const { run_id, artifact_id, sha256 } = asRecord(value)
  if (typeof run_id !== 'string' || !artifactIdPattern.test(run_id)
    || typeof artifact_id !== 'string' || !artifactIdPattern.test(artifact_id)
    || typeof sha256 !== 'string' || !sha256Pattern.test(sha256)) return
  return { run_id, artifact_id, sha256 }
}

export function readDraftArtifactDownloads(value: unknown): DraftArtifactDownload[] {
  const files = new Map<string, DraftArtifactDownload>()
  for (const raw of asArray(value)) {
    const row = asRecord(raw)
    const version = row.version
    if (row.publication_status !== 'draft' || typeof version !== 'number'
      || !Number.isSafeInteger(version) || version < 1) continue
    if (typeof row.name !== 'string' || !row.name.trim() || typeof row.run_id !== 'string'
      || typeof row.artifact_id !== 'string' || typeof asRecord(row.metadata).sha256 !== 'string') continue
    const file = readFile(row)
    if (file?.artifact_type !== 'office_document' || !file.metadata?.sha256) continue
    const prior = readPriorVersion(row.previous_version)
    if (version === 1 ? row.previous_version !== null : !prior) continue
    if (prior && prior.run_id === file.run_id && prior.artifact_id === file.artifact_id) continue
    files.set(file.uri, { ...file, artifact_type: 'office_document', metadata: file.metadata,
      publication_status: 'draft', version, previous_version: prior ?? null })
  }
  return [...files.values()]
}

/** Intermediate files must carry the original verifier digest, not a draft path. */
export function readIntermediateArtifactDownloads(value: unknown): AgentArtifactDownload[] {
  // Reject unverified entries before URI deduplication so they cannot hide a verified file.
  return readAgentArtifactDownloads(asArray(value).filter(raw =>
    sha256Pattern.test(asString(asRecord(asRecord(raw).metadata).sha256))))
}

export function readRuntimeOutputDownloads(payload: unknown): AgentArtifactDownload[] {
  const result = asRecord(payload)
  return result.success === true ? readAgentArtifactDownloads(asRecord(result.data).output_artifacts) : []
}

export class ArtifactDownloadIntegrityError extends Error {
  constructor() { super('文件未通过完整性核验，请刷新原任务回执后重试。') }
}

export async function verifiedArtifactDownload(response: Response, file: AgentArtifactDownload): Promise<Blob> {
  if (!response.ok) throw new Error('Artifact download failed')
  const receipt = file.metadata?.sha256
  const served = response.headers.get('X-Artifact-SHA256')
  const expected = receipt ?? served
  if (!expected || !sha256Pattern.test(expected)) throw new ArtifactDownloadIntegrityError()
  const bytes = await response.arrayBuffer()
  const digest = sha256(new Uint8Array(bytes))
  const actual = Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('')
  const size = file.metadata?.size_bytes
  const servedSize = response.headers.get('X-Artifact-Size')
  if (actual !== expected || (served !== null && served !== actual)
    || (size !== undefined && size !== bytes.byteLength)
    || (servedSize !== null && servedSize !== String(bytes.byteLength))) throw new ArtifactDownloadIntegrityError()
  return new Blob([bytes], { type: response.headers.get('Content-Type') || 'application/octet-stream' })
}
