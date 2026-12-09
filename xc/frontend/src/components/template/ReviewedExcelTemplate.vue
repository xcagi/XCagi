<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch, type CSSProperties } from 'vue'
import { useDialogFocus, useDialogScrollLock } from '@/composables/useDialogFocus'
import { sliceIdentity, useReviewedDocuments, type ReviewedDocument, type DocumentSlice } from '@/composables/useReviewedDocuments'
import { captureAuthSession, getAuthSessionEpoch } from '@/utils/authSessionCache'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import templatePreviewApi from '@/api/templatePreview'
import xcmaxMarketProxy from '@/api/xcmaxMarketProxy'
import { eltApi, type EltRun } from '@/api/elt'
import { readActiveExtensionModIdFromStorage } from '@/utils/xcagiStorageKeys'
import { BATCH_MAX_BYTES, BATCH_MAX_FILES, mergeIntakeReports, preflightDocuments, type IntakeReport } from '@/utils/documentIntake'
import { autoIngestStatusLabel, actionLabel, targetLabel } from '@/views/eltCenter/eltCenterShared'
import TemplateCandidatePreview from './TemplateCandidatePreview.vue'
import WorkbookEmployeeReport from './WorkbookEmployeeReport.vue'
import { workbookEmployeeReports } from './workbookEmployeeReport'
import { initialOptionalTemplateIndex, pickOptionalTemplate } from '@/domain/optionalTemplateSelection'

type Cell = { sheet: string; cell: string; value: string; kind: string; reason: string }
type Candidate = { id: string; label: string; explanation: string; clear: { sheet: string; cell: string }[] }
type Proposal = { version: string; parent_version: string | null; candidates: Candidate[]; result_previews?: { candidate_id: string; sha256: string; layout: Layout[]; layout_truncated: boolean }[]; evidence: unknown[]; model: { status: string; cells_sent?: number; cells_total?: number; truncated?: boolean; values_truncated?: boolean; input_messages?: unknown[]; input_summary?: unknown } }
type LayoutCell = { cell: string; value: string; formula: boolean; rowspan: number; colspan: number; bold: boolean; italic: boolean; font_size: number; font_color: string; fill: string; align: string }
type Layout = { sheet: string; widths: number[]; rows: { height: number; cells: LayoutCell[] }[]; truncated: boolean }
type Review = { usage_restrictions?: string[]; review_id: string; sha256: string; cells: Cell[]; sheets: string[]; model: string; proposal: Proposal; versions?: Proposal[]; layout?: Layout[]; layout_truncated?: boolean; selected_region?: { selection_basis?: string; print_area_mode?: string; source_print_areas?: { sheet: string; value: string }[]; derived_print_area?: string | null } | null }
type ClassificationRegion = { splitDraft?: string; value_extent?: string | null; suggested_labels?: string[]; context_warning?: string; reason?: string; anomaly_reason?: string; exclusion_role?: string; data_region?: boolean; continuation_context?: { parent_range: string; parent_header_row: number; header_row: number; matched_columns: number[] } | null; range: string; original_range?: string; labels: string[]; label_source?: string; range_source?: string; modified?: boolean; checked_cells: number; parent_heading: string; dependency_status: string; needs_confirmation: boolean; header_cells: { cell: string; value: string }[]; merged_ranges: string[]; dependencies?: { sheet: string; cell: string }[]; possible_shared_context: { cell: string; kind: string }[]; evidence: { label: string; cell: string; matched: string }[] }
type ClassificationSheet = { sheet: string; sheet_state?: string; processable?: boolean; processing_message?: string; labels: string[]; checked_cells: number; evidence: { label: string; cell: string; matched: string }[]; regions: ClassificationRegion[]; table_structure?: { cell_coverage?: { unassigned_cells?: number; nonempty_cells?: number } } }
type FragmentLinks = { items: { sheet: string; first: string; second: string; shared_dependencies: { sheet: string; cell: string }[]; repeated_header_observed: boolean; model_group_suggested?: boolean; status: string; selected?: boolean }[]; omitted: number }
type LogicalDocument = { logical_document_id: string; fragments: { sheet: string; range: string }[]; status: string }
type SuggestedDocument = { document_id: string; fragments: { sheet: string; range: string }[]; status: string }
type AutoSlice = DocumentSlice
type TemplateFamily = { members: number[]; reason: string }
type Checkpoint = { phase: 'ready' | 'paused' | 'inflight' | 'failed'; version: string; completed: number; total: number; max_calls: number; calls_in_round?: number; repair_rounds?: number; remaining_in_round?: number; message: string }
type ConversionReceipt = { converter: string; source_sha256: string; derived_sha256: string; purpose?: string; print_layout_verified?: boolean; warnings?: string[] }
type Classification = { usage_restrictions?: string[]; original_sha256?: string; conversion_receipt?: ConversionReceipt | null; template_write_state?: string; independent_confirmed?: boolean; confirmed_document_count?: number | null; document_count_status?: string; suggested_documents?: SuggestedDocument[]; suggested_document_count?: number | null; read_only_print_areas?: { sheet: string; value: string }[]; logical_documents?: LogicalDocument[]; fragment_links?: FragmentLinks; checkpoint?: Checkpoint | null; name: string; status: string; sha256?: string; message?: string; classification_id?: string; version?: string; confirmed?: boolean; model_status?: string; budget?: { calls: number; max_calls: number; unread: number }; input_messages?: unknown[]; input_summaries?: unknown[]; coverage?: { sheet: string; total: number; sent: number; unread: string[]; unassigned: string[]; model_unassigned?: string[]; value_truncated: string[]; deferred_large_values?: string[]; deferred_oversized_rows?: string[]; merged_sent: number; merged_omitted: number }[]; sheets: ClassificationSheet[] }
type RecentClassification = { usage_restrictions?: string[]; conversion_receipt?: ConversionReceipt | null; archive_version_id?: string | null; template_write_state?: string; checkpoint?: Checkpoint | null; classification_id: string; name: string; sha256: string; latest: { usage_restrictions?: string[]; conversion_receipt?: ConversionReceipt | null; version: string; confirmed: boolean; model_status: string; sheets: ClassificationSheet[]; logical_documents?: LogicalDocument[]; fragment_links?: FragmentLinks; coverage?: Classification['coverage']; input_messages?: unknown[]; input_summaries?: unknown[] } | null }
const props = withDefaults(defineProps<{ archiveOnSelect?: boolean }>(), { archiveOnSelect: false })
const emit = defineEmits<{ saved: []; stage: [stage: string] }>()
const file = ref<File | null>(null)
const files = ref<File[]>([])
const archiveKeys = ref<string[]>([])
const archiveProgress = ref('')
const archiveQuotaInfo = ref('')
const archiveQuotaMiB = ref<number | null>(null)
const composerDragOver = ref(false)
const composerDraft = ref('')
const requirementNotes = ref<string[]>([])
const fileInputRef = ref<HTMLInputElement | null>(null)
type ArchiveAsset = { id: string; name: string; state: string; versions: { id: string; version: number; status: string; sha256: string; classification_id: string | null }[] }
const archiveAssets = ref<ArchiveAsset[]>([])
const versionUploads = ref<Record<string, { file: File; requestKey: string }>>({})
const versionFileInputs: Record<string, HTMLInputElement | null> = {}
const classifications = ref<Classification[]>([])
const currentClassification = computed(() => classifications.value[files.value.indexOf(file.value as File)])
const modelFlow = computed(() => !!currentClassification.value?.classification_id)
function processableSheet(sheet: ClassificationSheet) { return sheet.processable !== false && (!sheet.sheet_state || sheet.sheet_state === 'visible') }
function processableSlice(item: Classification, slice: AutoSlice) {
  return slice.basis === 'model_group' && !!slice.fragments.length && slice.fragments.every(part => item.sheets.some(sheet => sheet.sheet === part.sheet && processableSheet(sheet)))
}
const selectedRows = ref<string[]>([])
const classificationConfirmed = computed(() => !!file.value && !!classifications.value[files.value.indexOf(file.value)]?.confirmed)
const platformModelProvider = ref('')
const platformModelId = ref('')
async function refreshPlatformModel() {
  try {
    const route = await xcmaxMarketProxy.llmResolveChatDefault() as {
      ok?: boolean; provider?: string; model?: string; display_name?: string
    } | null
    if (!route || route.ok === false) return
    platformModelProvider.value = String(route.provider || '').trim()
    platformModelId.value = String(route.model || route.display_name || '').trim()
  } catch {
    /* Keep generic「平台模型」 when resolve is unavailable for this session. */
  }
}
onMounted(() => { if (!props.archiveOnSelect) void refreshPlatformModel() })
const cancelAnalysis = ref(false)
const archiveRunPending = ref(false)
function needsNewModelRound(item: Classification) {
  return item.checkpoint?.phase === 'paused' || (item.checkpoint?.phase === 'failed' && (item.checkpoint.calls_in_round ?? 0) >= item.checkpoint.max_calls)
}
function modelRoundKey(item: Classification) {
  return JSON.stringify([selectionEpoch, item.classification_id, item.version, item.checkpoint?.version, item.checkpoint?.max_calls, item.checkpoint?.calls_in_round])
}
const newRoundTarget = computed(() => props.archiveOnSelect ? classifications.value.find(item => item.status === 'classified' && needsNewModelRound(item)) : undefined)
const newRoundKey = computed(() => newRoundTarget.value ? modelRoundKey(newRoundTarget.value) : '')
const startProcessingLabel = computed(() => newRoundTarget.value ? '继续处理' : '开始处理')
function stopArchiveProcessing() {
  if (!archiveRunPending.value || cancelAnalysis.value) return
  cancelAnalysis.value = true; archiveProgress.value = '停止后续处理，等待当前请求结果。'
}
const analysisProgress = ref('')
const classificationNotice = ref('')
const analysisErrors = ref<Record<string, string>>({})
const autoSlices = ref<Record<string, { version: string; slices: AutoSlice[] }>>({})
const templateFamilies = ref<Record<string, { version: string; families: TemplateFamily[] }>>({})
const recentClassifications = ref<RecentClassification[]>([])
const selectedRegion = ref('')
const selectedRegionCoordinates = ref<{ sheet: string; range: string } | null>(null)
const selectedRegionNeedsChoice = ref(false)
const previewSelectionReady = computed(() => {
  const coordinates = selectedRegionCoordinates.value
  if (!coordinates) return !props.archiveOnSelect && !selectedRegionNeedsChoice.value
  const item = classifications.value[files.value.indexOf(file.value as File)]
  return item?.sheets.filter(sheet => sheet.sheet === coordinates.sheet && processableSheet(sheet))
    .flatMap(sheet => sheet.regions).filter(region => region.range === coordinates.range).length === 1
})
const selectedPrintArea = ref(false)
const batchLabel = ref('unknown')
const labelNames: Record<string, string> = { quotation: '报价', delivery: '送货', purchase: '采购', attendance: '考勤', production: '生产', process: '工艺', material: '原料', inspection: '检验', template: '模板', ledger: '借还台账', calculation: '测算表', unknown: '未知/待理解' }
function classificationStatus(item: { confirmed?: boolean; model_status?: string; sheets: ClassificationSheet[] } | null) {
  if (!item) return '待确认'
  const unknown = item.sheets.some((sheet) => sheet.regions.some((region) => region.labels.includes('unknown')))
  if (item.confirmed && unknown) return '未知/待理解，用户已确认继续'
  if (item.confirmed) return item.model_status === 'returned' ? '模型建议已由用户确认' : '规则结果已由用户确认，模型未分析'
  return item.model_status === 'returned' ? '模型已返回，待确认' : '规则预筛，模型未分析'
}
const classificationGroups = computed(() => Object.entries(labelNames).map(([key, name]) => ({
  key, name, files: classifications.value.flatMap((item) => item.sheets.flatMap((sheet) => sheet.regions.filter((region) => region.labels.includes(key)).map((region) => `${item.name} / ${sheet.sheet} / ${region.range}`))),
})).filter((group) => group.files.length))
const name = ref('')
const review = ref<Review | null>(null)
function restrictions(item?: { usage_restrictions?: string[]; conversion_receipt?: ConversionReceipt | null } | null) {
  const receipt = item?.conversion_receipt
  const limited = receipt?.purpose === 'data_template_test_only' || receipt?.print_layout_verified === false
  return [...new Set([...(item?.usage_restrictions || []), ...(receipt?.warnings || []), ...(limited ? ['仅数据/模板测试；打印版式未验证，不可发布企业模板库。'] : [])])]
}
const currentRestrictions = computed(() => [...new Set([
  ...restrictions(classifications.value[files.value.indexOf(file.value as File)]),
  ...(review.value?.usage_restrictions || []),
])])
const publicationRestricted = computed(() => currentRestrictions.value.length > 0)

const candidateIndex = ref(initialOptionalTemplateIndex(props.archiveOnSelect))
const proposals = ref<Proposal[]>([])
const selectedVersion = ref(0)
const proposal = computed(() => proposals.value[selectedVersion.value])
const processingDiagnostic = computed(() => {
  const model = proposal.value?.model
  if (model?.status === 'returned') return '模型已返回候选建议，仍需核对。'
  return '模型调用未完成，请查看处理诊断。'
})
const feedback = ref('')
const selectedSliceKey = ref('')
const sheetIndex = ref(0)
const publishToTenant = ref(false)
watch(publicationRestricted, value => { if (value) publishToTenant.value = false }, { flush: 'sync' })
const selected = computed(() => proposal.value?.candidates[candidateIndex.value]?.clear || [])
const error = ref('')
const busy = ref(false)
const blockedCandidateKeys = ref<string[]>([])
const blockedFeedbackKeys = ref<string[]>([])
function modelFailureState(err: unknown) {
  type Failure = { code?: string; error_code?: string; outcome_unknown?: boolean; retryable?: boolean }
  const payload = (err as { data?: Failure & { detail?: Failure } })?.data
  return payload?.detail || payload
}
function modelOutcomeUnknown(err: unknown) {
  const state = modelFailureState(err)
  return state?.outcome_unknown === true || !(state?.outcome_unknown === false || state?.retryable === true || ['notice_not_published', 'login_notice_required', 'model_connection_error', 'model_configuration_error'].includes(state?.code || state?.error_code || ''))
}
const savedId = ref('')
const savedReused = ref(false)
const savedModelStatus = ref('')
let resumePipelineRunning = false
let resumePipelineRequested = false
let resumePipelineDocument: ReviewedDocument | null = null
async function resumeRecoveredDocuments(doc: ReviewedDocument) {
  if (cancelAnalysis.value || currentClassification.value?.classification_id !== doc.classificationId || currentClassification.value?.version !== doc.classificationVersion) return
  resumePipelineDocument = doc
  resumePipelineRequested = true
  if (resumePipelineRunning) return
  resumePipelineRunning = true
  try {
    while (resumePipelineRequested && !cancelAnalysis.value && !busy.value) {
      resumePipelineRequested = false
      await runModelPipeline()
    }
  } finally { resumePipelineRunning = false }
}
watch(busy, value => { if (!value && resumePipelineRequested && resumePipelineDocument) void resumeRecoveredDocuments(resumePipelineDocument) })
const documentWorkspace = useReviewedDocuments({
  capture: captureFileOperation, outcomeUnknown: modelOutcomeUnknown, saved: () => emit('saved'),
  recovered: doc => { void resumeRecoveredDocuments(doc) },
})
const activeDocumentKey = ref('')
const activeDocument = computed(() => documentWorkspace.records.value[activeDocumentKey.value])
const activeDocumentProposal = computed(() => activeDocument.value && documentWorkspace.proposal(activeDocument.value))
const documentOriginalPreview = ref(false)
const documentWorkPending = computed(() => documentWorkspace.documents.value.some(doc => !!doc.phase))
const documentWorkLabel = computed(() => { const doc = documentWorkspace.documents.value.find(item => !!item.phase && item.phase !== 'saving'); return doc ? `${doc.displayName}：${documentPhase(doc)}` : '' })
function relatedDocuments(doc: ReviewedDocument): ReviewedDocument[] {
  const stored = templateFamilies.value[doc.classificationId]
  if (!stored || stored.version !== doc.classificationVersion) return [doc]
  const family = stored.families.find(item => item.members.includes(doc.slice.index))
  if (!family) return [doc]
  return family.members.map(index => documentWorkspace.documents.value.find(item => item.classificationId === doc.classificationId && item.classificationVersion === doc.classificationVersion && item.slice.index === index)).filter((item): item is ReviewedDocument => !!item)
}
function isFamilyRepresentative(doc: ReviewedDocument) { return relatedDocuments(doc)[0] === doc }
function openDocument(doc: ReviewedDocument) {
  activeDocumentKey.value = doc.key; expandedCandidateIndex.value = null; documentOriginalPreview.value = false; templatePickerOpen.value = true
  if (doc.unknown && !doc.review) void documentWorkspace.recoverCandidate(doc)
  else if (!doc.review && !doc.phase && !doc.error) void documentWorkspace.generate(doc)
}
function selectDocumentCandidate(index: number) {
  const doc = activeDocument.value
  if (!doc) return
  documentWorkspace.choose(doc, index)
  expandedCandidateIndex.value = null; documentOriginalPreview.value = false
}
function documentLayout(index: number) {
  return index < 0 ? activeDocument.value?.review?.layout?.[0] : activeDocumentProposal.value?.result_previews?.[index]?.layout?.[0]
}
const a4ScaleObservers = new Map<number, ResizeObserver>()
function bindA4Scale(el: Element | { $el?: unknown } | null, index: number) {
  const prev = a4ScaleObservers.get(index)
  if (prev) { prev.disconnect(); a4ScaleObservers.delete(index) }
  const node = el && typeof el === 'object' && !(el instanceof Element) ? el.$el : el
  if (!(node instanceof HTMLElement)) return
  const scaleLayer = node.querySelector('.reviewed-template__a4-scale') as HTMLElement | null
  const table = node.querySelector('table') as HTMLElement | null
  if (!scaleLayer || !table) return
  const apply = () => {
    const natural = table.scrollWidth || table.offsetWidth || 1
    const available = node.clientWidth || 1
    const scale = Math.min(1, available / natural)
    scaleLayer.style.transform = `scale(${scale})`
    scaleLayer.style.width = `${100 / scale}%`
  }
  apply()
  if (typeof ResizeObserver === 'undefined') return
  const observer = new ResizeObserver(apply)
  observer.observe(node)
  a4ScaleObservers.set(index, observer)
}
async function saveActiveDocument() {
  const doc = activeDocument.value
  if (!doc || !documentWorkspace.canSave(doc)) return
  const saving = documentWorkspace.save(doc)
  closeCandidatePicker()
  await saving
}
function documentPhase(doc: ReviewedDocument) {
  return doc.phase === 'generating' ? '生成中' : doc.phase === 'refining' ? '整理中' : doc.phase === 'saving' ? '保存中' : doc.unknown ? '待核对' : doc.error ? '未完成' : doc.intakePending ? (documentWorkspace.saved(doc) ? '已保存·后台核对中' : '后台核对中') : doc.intakeError ? (documentWorkspace.saved(doc) ? '已保存·入库待核对' : '入库待核对') : documentWorkspace.saved(doc) ? '已保存' : ''
}
function selectExpandedDocumentCandidate() { if (expandedCandidateIndex.value !== null && expandedCandidateIndex.value >= 0) selectDocumentCandidate(expandedCandidateIndex.value) }
async function submitDocumentRequirement(note: string) {
  const doc = documentWorkspace.resolve(note)
  if (!doc) { error.value = '请明确要整理哪份模板。'; return }
  if (doc.phase || doc.unknown) { error.value = doc.unknown ? '该模板处理结果待核对，暂勿重复发送。' : '该模板正在处理，请稍候。'; return }
  if (!doc.review) { error.value = '该模板候选尚未生成。'; return }
  error.value = ''
  const current = captureFileOperation()
  const result = await documentWorkspace.refine(doc, note)
  if (!current() || documentWorkspace.records.value[doc.key] !== doc) return
  if (result) { requirementNotes.value.push(note); if (composerDraft.value.trim() === note) composerDraft.value = '' }
  else error.value = doc.error
}
type IntakePlan = { run_id: string; mod_id: string; candidate_sha256: string; knowledge: { action: string; documents: number }; business: EltRun }
const intakePlan = ref<IntakePlan | null>(null)
const intakePending = ref(false)
const intakeError = ref('')
const workbookReports = computed(() => {
  const ready = (doc?: { intake: unknown; intakePending: boolean } | null) => !!doc?.intake && !doc.intakePending
  if (props.archiveOnSelect) {
    if (ready(activeDocument.value)) return workbookEmployeeReports(activeDocument.value?.intake)
    const found = documentWorkspace.documents.value.find(doc => ready(doc))
    if (found) return workbookEmployeeReports(found.intake)
  }
  if (!intakePending.value && !intakeError.value && intakePlan.value) return workbookEmployeeReports(intakePlan.value)
  return []
})
const currentComposerNote = computed(() => [...requirementNotes.value, composerDraft.value.trim()].filter(Boolean).join('\n').trim().slice(0, 4000))
const intakeSelectionKey = computed(() => JSON.stringify([review.value?.review_id, proposal.value?.version,
  proposal.value?.candidates[candidateIndex.value]?.id, selected.value, name.value.trim(), currentComposerNote.value]))
let preparedSelectionKey = ''
let intakeGeneration = 0
let intakeTimer: ReturnType<typeof setTimeout> | null = null
function resetIntake() {
  intakeGeneration += 1
  if (intakeTimer) clearTimeout(intakeTimer)
  intakeTimer = null; intakePlan.value = null; intakePending.value = false; intakeError.value = ''
  preparedSelectionKey = ''
}
const intakeWritableRows = computed(() => {
  const run = intakePlan.value?.business
  if (!run?.summary) return 0
  return Number(run.summary.new || 0) + Number(run.summary.update || 0)
})
const intakeZeroRowWarning = computed(() => (
  !!intakePlan.value && !intakePending.value && !intakeError.value
  && intakePlan.value.business?.status === 'preview_ready'
  && intakeWritableRows.value <= 0
))
const canConfirmIntake = computed(() => {
  const run = intakePlan.value?.business
  return canCommitSelectedTemplate() && !intakePending.value && !intakeError.value
    && preparedSelectionKey === intakeSelectionKey.value && intakePlan.value?.mod_id === readActiveExtensionModIdFromStorage()
    && run?.status === 'preview_ready' && !!run.preview_revision
    && [run.summary.new, run.summary.update, run.summary.skip, run.summary.error].every(value => Number.isFinite(value) && value >= 0)
})
async function prepareIntake() {
  if (!canCommitSelectedTemplate()) return
  resetIntake()
  const generation = intakeGeneration, selection = intakeSelectionKey.value, modId = readActiveExtensionModIdFromStorage()
  const fileCurrent = captureFileOperation()
  const current = () => fileCurrent() && generation === intakeGeneration && selection === intakeSelectionKey.value && modId === readActiveExtensionModIdFromStorage()
  intakePending.value = true
  const accept = (run: EltRun) => {
    if (!current()) return
    intakePlan.value!.business = run
    if (run.status === 'preview_ready' && run.preview_revision) {
      preparedSelectionKey = selection; intakePending.value = false
    } else if (['queued', 'previewing'].includes(run.status)) {
      intakeTimer = setTimeout(() => { void poll() }, 800)
    } else {
      intakePending.value = false
      intakeError.value = run.error?.message || '业务预演尚未得到可确认的结果，未开始写入；请重新预演。'
    }
  }
  const poll = async () => {
    if (!current() || !intakePlan.value) return
    try {
      const run = await eltApi.run(intakePlan.value.run_id)
      if (current()) accept(run)
    } catch (err) {
      if (current()) { intakePending.value = false; intakeError.value = err instanceof Error ? err.message : '读取预演失败，未开始写入' }
    }
  }
  try {
    const form = new FormData()
    form.append('review_id', review.value!.review_id); form.append('proposal_version', proposal.value.version)
    form.append('candidate_id', proposal.value.candidates[candidateIndex.value].id)
    form.append('selections', JSON.stringify(selected.value)); form.append('name', name.value.trim())
    form.append('composer_note', currentComposerNote.value)
    const result = await templatePreviewApi.previewReviewedIntake(form) as { intake: IntakePlan }
    if (!current()) return
    if (!result.intake?.run_id || result.intake.mod_id !== modId || result.intake.business?.id !== result.intake.run_id) throw new Error('预演范围无法核实，未开始写入；请重新预演。')
    intakePlan.value = result.intake
    accept(result.intake.business)
  } catch (err) {
    if (current()) { intakePending.value = false; intakeError.value = err instanceof Error ? err.message : '入库预演失败，未开始写入' }
  }
}
watch(intakeSelectionKey, resetIntake, { flush: 'sync' })
watch(() => [review.value?.review_id, proposal.value?.version, candidateIndex.value], () => {
  if (review.value && canCommitSelectedTemplate()) void prepareIntake()
}, { flush: 'post' })
const ingestBatchId = ref('')
const kbProgress = ref<{ stage?: string; pct?: number; message?: string; error?: string; document_written?: boolean; rag_enabled?: boolean | null; embedding_count?: number | null; index_status?: string } | null>(null)
const businessProgress = ref<{ stage?: string; pct?: number; message?: string; error?: string } | null>(null)
let ingestPollTimer: ReturnType<typeof setInterval> | null = null
let ingestPollGeneration = 0
function stopIngestPoll() {
  ingestPollGeneration += 1
  if (ingestPollTimer) {
    clearInterval(ingestPollTimer)
    ingestPollTimer = null
  }
}
async function pollIngestProgress() {
  const id = ingestBatchId.value, generation = ingestPollGeneration
  const sessionCurrent = captureOperation()
  const current = () => sessionCurrent() && generation === ingestPollGeneration && id === ingestBatchId.value
  if (!id || !current()) return
  try {
    const data = await eltApi.autoIngestProgress(id)
    if (!current()) return
    kbProgress.value = data.kb_progress || null
    businessProgress.value = data.business_progress || null
    const terminal = ['applied', 'partial', 'completed_empty', 'failed', 'withdrawn', 'awaiting_confirmation', 'rejected'].includes(String(data.status || ''))
    if (terminal) {
      stopIngestPoll()
      savedModelStatus.value = `自动入库批次 ${id}（状态 ${autoIngestStatusLabel(data.status)}）。请到审批工作台核对结果与可用的撤回操作。`
    }
  } catch (err) {
    if (!current()) return
    businessProgress.value = {
      stage: 'error',
      pct: Number(businessProgress.value?.pct || 0),
      message: err instanceof Error ? err.message : '进度读取失败',
      error: 'poll_failed',
    }
  }
}
function startIngestPoll(batchId: string) {
  stopIngestPoll()
  ingestBatchId.value = batchId
  void pollIngestProgress()
  ingestPollTimer = setInterval(() => { void pollIngestProgress() }, 800)
}
function layoutFor(index: number) { return index === 0 ? review.value?.layout?.[sheetIndex.value] : proposal.value?.result_previews?.[index - 1]?.layout?.[sheetIndex.value] }
const expandedCandidateIndex = ref<number | null>(null)
// Restore the #2856 picker boundary; opening it never starts processing.
const templatePickerOpen = ref(false)
const candidatePickerPanel = ref<HTMLElement | null>(null)
const candidateCapsule = ref<HTMLButtonElement | null>(null)
const candidatePickerId = useId()
const chosenCandidate = computed(() => proposal.value?.candidates[candidateIndex.value])
function closeCandidatePicker() { templatePickerOpen.value = false }
function openCandidatePicker() {
  if (busy.value || !proposal.value?.candidates.length) return
  templatePickerOpen.value = !templatePickerOpen.value
}
useDialogFocus(candidatePickerPanel, () => props.archiveOnSelect && templatePickerOpen.value, closeCandidatePicker)
useDialogScrollLock(() => props.archiveOnSelect && templatePickerOpen.value)
function openCandidatePreview(index: number) {
  if (proposal.value?.candidates[index]) expandedCandidateIndex.value = index
}
function candidateSliceBlocked(item: Classification | undefined, slice: AutoSlice) {
  return props.archiveOnSelect && blockedCandidateKeys.value.includes(JSON.stringify([item?.classification_id, item?.version, slice.index, sliceIdentity(slice)]))
}
function selectExpandedCandidate() {
  if (expandedCandidateIndex.value === null || busy.value) return
  pickCandidate(expandedCandidateIndex.value); expandedCandidateIndex.value = null
}
watch([review, selectedVersion], () => { expandedCandidateIndex.value = null; closeCandidatePicker() })
watch(busy, value => { if (value && (!props.archiveOnSelect || !documentWorkspace.documents.value.length)) closeCandidatePicker() })
watch(activeDocument, doc => { if (!doc) { closeCandidatePicker(); expandedCandidateIndex.value = null; documentOriginalPreview.value = false } })
watch(() => activeDocumentProposal.value?.version, () => { expandedCandidateIndex.value = null; documentOriginalPreview.value = false })
function equivalentTo(index: number): number | null {
  const candidates = proposal.value?.candidates || []
  const signature = (candidate: Candidate) => JSON.stringify(candidate.clear.map((item) => JSON.stringify([item.sheet, item.cell])).sort())
  if (!candidates[index]) return null
  const prior = candidates.findIndex((candidate, i) => i < index && signature(candidate) === signature(candidates[index]))
  return prior < 0 ? null : prior + 1
}
function cellStyle(cell: LayoutCell): CSSProperties {
  return { fontWeight: cell.bold ? 'bold' : 'normal', fontStyle: cell.italic ? 'italic' : 'normal', fontSize: `${cell.font_size}pt`, color: /^[0-9a-fA-F]{6}$/.test(cell.font_color) ? `#${cell.font_color}` : undefined, backgroundColor: /^[0-9a-fA-F]{6}$/.test(cell.fill) ? `#${cell.fill}` : undefined, textAlign: ['left', 'right', 'center'].includes(cell.align) ? cell.align as CSSProperties['textAlign'] : undefined }
}
function switchVersion(index: number) { selectedVersion.value = index; candidateIndex.value = initialOptionalTemplateIndex(props.archiveOnSelect) }
let alive = true
let operationEpoch = 0
let selectionEpoch = 0
let selectedFilesCurrent: (() => boolean) | null = null
function captureOperation() {
  const currentSession = captureAuthSession(), epoch = operationEpoch
  return () => alive && epoch === operationEpoch && currentSession()
}
function captureFileOperation() {
  const current = captureOperation(), selectedScope = selectedFilesCurrent, epoch = selectionEpoch
  return () => current() && epoch === selectionEpoch && !!selectedScope?.()
}
function resetReview() {
  resetIntake()
  review.value = null; proposals.value = []; selectedVersion.value = 0; candidateIndex.value = initialOptionalTemplateIndex(props.archiveOnSelect)
  savedId.value = ''; savedReused.value = false; savedModelStatus.value = ''; ingestBatchId.value = ''; kbProgress.value = null; businessProgress.value = null; stopIngestPoll(); sheetIndex.value = 0
  feedback.value = ''; publishToTenant.value = false
}
function resetSelectionState() {
  archiveRunPending.value = false
  documentWorkspace.reset(); activeDocumentKey.value = ''; documentOriginalPreview.value = false
  closeCandidatePicker(); expandedCandidateIndex.value = null
  blockedCandidateKeys.value = []
  blockedFeedbackKeys.value = []
  autoSlices.value = {}; selectedSliceKey.value = ''
  resetReview()
  file.value = null
  classifications.value = []
  selectedRows.value = []
  selectedRegion.value = ''
  selectedRegionCoordinates.value = null
  selectedRegionNeedsChoice.value = false
  selectedPrintArea.value = false
  name.value = ''
  analysisProgress.value = ''; analysisErrors.value = {}; classificationNotice.value = ''
}
watch([getAuthSessionEpoch, () => productReadAccountEpoch.value], () => {
  const hadWork = busy.value || files.value.length || archiveAssets.value.length || recentClassifications.value.length
  operationEpoch += 1; selectionEpoch += 1; selectedFilesCurrent = null
  files.value = []; archiveKeys.value = []; archiveAssets.value = []; recentClassifications.value = []; versionUploads.value = {}
  archiveQuotaInfo.value = ''; archiveQuotaMiB.value = null; archiveProgress.value = ''
  resetSelectionState(); busy.value = false
  error.value = hadWork ? '登录身份已变化，已停止后续原件处理；请在当前账号重新选择文件，已发出的请求请在原账号核对。' : ''
  emit('stage', 'archive')
}, { flush: 'sync' })
onBeforeUnmount(() => { resetIntake(); stopIngestPoll(); alive = false; operationEpoch += 1; selectionEpoch += 1 })
const BATCH_BYTE_LIMIT = BATCH_MAX_BYTES
const intakeReport = ref<IntakeReport | null>(null)
/** 单份文档生成的上限，略大于后端模板调用绝对上限（600 秒）。 */
const GENERATE_TIMEOUT_MS = 11 * 60 * 1000
function batchBytes(items: File[]) {
  return items.reduce((sum, item) => sum + item.size, 0)
}
function openPicker(folder: boolean) {
  if (!alive || busy.value || documentWorkPending.value) return
  const input = fileInputRef.value
  if (!input) return
  if (folder) input.setAttribute('webkitdirectory', '')
  else input.removeAttribute('webkitdirectory')
  input.multiple = true
  input.click()
}
function openFilePicker() {
  openPicker(false)
}
function openFolderPicker() {
  openPicker(true)
}
function startProcessing(approvedRoundKey = '') {
  if (!alive || busy.value || archiveRunPending.value) return
  if (props.archiveOnSelect && documentWorkspace.documents.value.some(doc => !!doc.phase)) return
  const note = composerDraft.value.trim()
  if (props.archiveOnSelect) {
    const current = captureFileOperation()
    const approval = approvedRoundKey === newRoundKey.value ? approvedRoundKey : ''
    cancelAnalysis.value = false; archiveRunPending.value = true
    void classify(approval).then(() => { if (current() && !cancelAnalysis.value && note && composerDraft.value.trim() === note && documentWorkspace.documents.value.length) void submitDocumentRequirement(note) }).finally(() => { if (current()) archiveRunPending.value = false })
    return
  }
  if (note) {
    requirementNotes.value = [...requirementNotes.value, note]
    feedback.value = note
    composerDraft.value = ''
  }
  void classify()
}
function submitComposerRequirement() {
  if (!alive || busy.value) return
  const note = composerDraft.value.trim()
  if (!note) return
  if (props.archiveOnSelect && documentWorkspace.documents.value.length) { void submitDocumentRequirement(note); return }
  if (props.archiveOnSelect) { if (files.value.length) startProcessing(); else error.value = '请先添加文件。'; return }
  if (props.archiveOnSelect && review.value) {
    const current = captureFileOperation()
    feedback.value = note
    void refine().then(succeeded => {
      if (!succeeded || !current()) return
      requirementNotes.value = [...requirementNotes.value, note]
      if (composerDraft.value.trim() === note) composerDraft.value = ''
    })
    return
  }
  requirementNotes.value = [...requirementNotes.value, note]
  feedback.value = note
  composerDraft.value = ''
  if (props.archiveOnSelect && files.value.length && !review.value) void classify()
}
function onComposerDragEnter(event: DragEvent) {
  if (!alive || busy.value) return
  event.preventDefault()
  composerDragOver.value = true
}
function onComposerDragOver(event: DragEvent) {
  if (!alive || busy.value) return
  event.preventDefault()
  composerDragOver.value = true
}
function onComposerDragLeave(event: DragEvent) {
  const target = event.currentTarget as HTMLElement | null
  const related = event.relatedTarget as Node | null
  if (target && related && target.contains(related)) return
  composerDragOver.value = false
}
function applyChosenFiles(list: File[], report: IntakeReport) {
  if (!alive || busy.value || documentWorkPending.value) return
  const canAppend = classifications.value.some((item) => item.status === 'classified')
  if (canAppend && files.value.length) {
    const appended = report.accepted
    const next = [...files.value, ...appended]
    if (next.length > BATCH_MAX_FILES) {
      error.value = `一次最多上传 ${BATCH_MAX_FILES} 个文件，请分批上传`
      return
    }
    if (batchBytes(next) > BATCH_BYTE_LIMIT) {
      error.value = '本批文件超过 50 MB，请分批上传'
      return
    }
    intakeReport.value = mergeIntakeReports(intakeReport.value, report)
    if (!appended.length) { error.value = ''; return }
    const keptKeys = files.value.map((_, index) => archiveKeys.value[index] || crypto.randomUUID())
    files.value = next
    archiveKeys.value = [...keptKeys, ...appended.map(() => crypto.randomUUID())]
    error.value = ''
    return
  }
  files.value = list
  archiveKeys.value = files.value.map(() => crypto.randomUUID())
  intakeReport.value = report
  archiveProgress.value = ''
  selectionEpoch += 1; selectedFilesCurrent = captureAuthSession()
  resetSelectionState()
  const oversize = report.items.find((item) => item.reason === 'too_large')
  const batchOverflow = report.items.some((item) => item.reason === 'too_large' && item.detail.startsWith('本批'))
  if (list.length > BATCH_MAX_FILES) {
    error.value = `一次最多上传 ${BATCH_MAX_FILES} 个文件，请分批上传`
  } else if (batchOverflow) {
    files.value = []
    archiveKeys.value = []
    error.value = '本批文件超过 50 MB，请分批上传'
  } else if (oversize) {
    files.value = []
    archiveKeys.value = []
    error.value = `「${oversize.name}」超过 50 MB，请分批上传`
  } else {
    error.value = report.blocked ? '没有可导入的文件：请选择 Excel 或对账单 Word（.xlsx / .xls / .docx）' : ''
  }
  analysisProgress.value = ''; analysisErrors.value = {}
  classificationNotice.value = ''
  emit('stage', 'archive')
}
function droppedEntries(event: DragEvent): FileSystemEntry[] {
  return Array.from(event.dataTransfer?.items || []).flatMap((item) => {
    const entry = item.webkitGetAsEntry?.()
    return entry ? [entry] : []
  })
}
async function collectDropped(entry: FileSystemEntry, found: File[]) {
  if (found.length > 1000) return
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, () => reject(new Error('unreadable'))))
    found.push(file)
    return
  }
  if (!entry.isDirectory) return
  const reader = (entry as FileSystemDirectoryEntry).createReader()
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, () => reject(new Error('unreadable'))))
    if (!batch.length) return
    for (const child of batch) {
      await collectDropped(child, found)
      if (found.length > 1000) return
    }
  }
}
async function onComposerDrop(event: DragEvent) {
  event.preventDefault()
  composerDragOver.value = false
  if (!alive || busy.value || documentWorkPending.value) return
  const entries = droppedEntries(event)
  const folder = entries.some((entry) => entry.isDirectory)
  let list: File[] = []
  try {
    if (folder) {
      for (const entry of entries) {
        await collectDropped(entry, list)
        if (list.length > 1000) break
      }
    } else list = Array.from(event.dataTransfer?.files || [])
  } catch {
    error.value = '文件夹没有读完，请改为选择其中的文件'
    return
  }
  if (!list.length) {
    error.value = folder ? '文件夹是空的或没有可读取的文件' : '请拖入 Excel 或对账单 Word（.xlsx / .xls / .docx）'
    return
  }
  const report = preflightDocuments(list, 'template')
  if (report.blocked) {
    intakeReport.value = report
    error.value = '没有可导入的文件：请选择 Excel 或对账单 Word（.xlsx / .xls / .docx）'
    return
  }
  applyChosenFiles(report.accepted, report)
}
function choose(event: Event) {
  if (!alive || busy.value) return
  const input = event.target as HTMLInputElement
  const folder = input.hasAttribute('webkitdirectory')
  const raw = Array.from(input.files || [])
  input.value = ''
  input.removeAttribute('webkitdirectory')
  if (!raw.length) {
    if (folder) error.value = '文件夹是空的或没有可读取的文件'
    return
  }
  const report = preflightDocuments(raw, 'template')
  if (report.blocked && folder) {
    intakeReport.value = report
    error.value = '文件夹里没有 Excel 或对账单 Word（.xlsx / .xls / .docx）'
    return
  }
  applyChosenFiles(report.accepted, report)
}
function confirmLegacyScope(form: FormData, name: string, hash: string, current: () => boolean) {
  if (!current()) return false
  if (!/^[a-f0-9]{64}$/i.test(hash)) throw new Error('无法绑定旧 XLS 原件哈希，请刷新档案或重新选择文件')
  if (!window.confirm(`${name}\n原件 SHA-256：${hash}\n保留原件并生成派生副本，仅数据/模板测试；打印版式未验证，不可发布企业模板库。自定义纸张、WPS 扩展等未验证项会另行提示。是否继续？`)) return false
  if (!current()) return false
  form.append('legacy_test_only', 'true'); form.append('legacy_source_sha256', hash.toLowerCase())
  return true
}
async function authorizeLegacyFile(form: FormData, source: File, current: () => boolean) {
  if (!/\.xls$/i.test(source.name)) return true
  if (props.archiveOnSelect) { error.value = '请先将旧 XLS 转换为 XLSX 后处理。'; return false }
  if (!globalThis.crypto?.subtle) throw new Error('当前环境不能校验旧 XLS 哈希，请使用安全连接')
  const bytes = await source.arrayBuffer()
  if (!current()) return false
  const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes)
  if (!current()) return false
  const hash = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
  return confirmLegacyScope(form, source.name, hash, current)
}
async function classify(approvedRoundKey = '') {
  const current = captureFileOperation()
  if (!current()) return
  if (busy.value || !files.value.length || files.value.length > 200) return
  if (batchBytes(files.value) > BATCH_BYTE_LIMIT) {
    error.value = '本批文件超过 50 MB，请分批上传'; return
  }
  busy.value = true; error.value = ''
  emit('stage', 'classification')
  try {
    const previousSelection = file.value
    const results: Classification[] = []
    const batchFiles = [...files.value], requestKeys = [...archiveKeys.value]
    for (const [index, item] of batchFiles.entries()) {
      if (!current()) return
      if (props.archiveOnSelect && cancelAnalysis.value) break
      const existing = props.archiveOnSelect ? classifications.value[index] : undefined
      if (existing?.status === 'classified') { results.push(existing); continue }
      archiveProgress.value = `归档及分类 ${index + 1}/${files.value.length}：${item.name}`
      try {
        const form = new FormData(); form.append('file', item); form.append('request_key', requestKeys[index])
        if (!await authorizeLegacyFile(form, item, current)) {
          if (!current()) return
          results.push({ name: item.name, status: 'unsupported', sheets: [], message: props.archiveOnSelect ? '请先将旧 XLS 转换为 XLSX 后处理。' : '已取消旧 XLS 有限用途转换；未上传。' }); continue
        }
        if (!current() || (props.archiveOnSelect && cancelAnalysis.value)) break
        const result = await templatePreviewApi.archiveClassifyExcel(form) as Classification
        if (!current()) return
        results.push(result)
      } catch (err) { if (!current()) return;
        results.push({ name: item.name, status: 'unsupported', sheets: [], message: `${err instanceof Error ? err.message : '归档或分类未完成'}；请先查看原件档案核对，勿重新选择文件重复上传。` })
      }
    }
    if (!current()) return
    classifications.value = results
    const allOk = results.every((item) => item.status === 'classified')
    archiveProgress.value = props.archiveOnSelect && allOk
      ? '归档分类完成，正在准备候选模板…'
      : allOk
        ? '原件已归档并完成规则预筛，请继续核对单据分类、片段边界和续表关系。'
        : '本批处理结束；失败或结果未知的文件不可继续，请核对后重试。'
    const index = results.findIndex((item) => item.status === 'classified')
    if (index >= 0 && (!props.archiveOnSelect || !previousSelection || results[files.value.indexOf(previousSelection)]?.status !== 'classified')) selectFile(index)
    if (index >= 0) emit('stage', classificationConfirmed.value ? review.value ? 'template' : 'cleaning' : 'fragments')
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '分类失败' }
  finally { if (current()) busy.value = false }
  if (!current() || !props.archiveOnSelect) return
  if (cancelAnalysis.value) { archiveProgress.value = '已停止后续处理。'; return }
  const failed = classifications.value.filter((item) => item.status !== 'classified')
  if (failed.length) {
    error.value = failed.map((item) => item.message || `${item.name}未完成`).join('；')
  }
  const eligible = classifications.value.map((item, index) => ({ item, index })).filter(({ item }) => item.status === 'classified' && item.sheets.some(sheet => processableSheet(sheet) && sheet.regions.length))
  if (!eligible.length) {
    if (failed.length) { archiveProgress.value = '文件处理未完成，可点击开始处理重试。'; return }
    error.value = currentClassification.value?.sheets.find(sheet => !processableSheet(sheet))?.processing_message || '当前文件没有可处理的可见工作表区域；原件保持不变。'
    archiveProgress.value = '当前文件无法生成独立候选，请选择可处理的可见区域。'
    return
  }
  for (const { item, index } of eligible) {
    if (!current()) return
    if (cancelAnalysis.value) { archiveProgress.value = '已停止后续处理。'; return }
    if (!item.classification_id) continue
    selectFile(index)
    const approveNewRound = !!approvedRoundKey && approvedRoundKey === modelRoundKey(item)
    if (approveNewRound) approvedRoundKey = ''
    await runModelPipeline(approveNewRound)
  }
  if (current() && cancelAnalysis.value) { archiveProgress.value = '已停止后续处理。'; return }
  if (current() && eligible.length) {
    const incomplete = eligible.some(({ item }) => item.model_status !== 'returned') || documentWorkspace.documents.value.some(doc => !doc.review || !!doc.error || doc.unknown)
    archiveProgress.value = incomplete || failed.length ? (documentWorkspace.documents.value.length ? '部分模板未完成，请核对。' : '模型分类尚未完成，未生成模板。') : documentWorkspace.documents.value.length ? '模板已生成。' : '未识别到可处理模板。'
    const failures = [...failed.map(item => item.message || `${item.name}未完成`), ...eligible.filter(({ item }) => item.model_status !== 'returned' || !!analysisErrors.value[item.classification_id!]).map(({ item }) => `${item.name}：${analysisErrors.value[item.classification_id!] || item.checkpoint?.message || '模型处理未完成'}`)]
    if (failures.length) error.value = failures.join('；')
  }
}
async function loadArchiveQuota() {
  const current = captureOperation()
  if (!current()) return
  try {
    const quota = await templatePreviewApi.archiveQuota() as { configured: boolean; using_default?: boolean; limit_bytes: number; reserved_bytes: number }
    if (!current()) return
    const prefix = quota.using_default || !quota.configured ? '默认 10 GiB：' : ''
    archiveQuotaInfo.value = `${prefix}已预留 ${quota.reserved_bytes} / ${quota.limit_bytes} 字节`
  } catch (err) { if (!current()) return; archiveQuotaInfo.value = err instanceof Error ? err.message : '无法读取配额' }
}
async function saveArchiveQuota() {
  const current = captureOperation()
  if (!current()) return
  const value = archiveQuotaMiB.value
  if (!value || !Number.isSafeInteger(value) || value < 1 || value > 1048576) { archiveQuotaInfo.value = '请输入 1 至 1048576 MiB 的整数'; return }
  try {
    const form = new FormData(); form.append('limit_bytes', String(value * 1024 * 1024))
    await templatePreviewApi.setArchiveQuota(form)
    if (!current()) return
    await loadArchiveQuota()
  } catch (err) { if (!current()) return; archiveQuotaInfo.value = err instanceof Error ? err.message : '配额设置失败' }
}
async function loadArchiveAssets() {
  const current = captureOperation()
  if (!current()) return
  try {
    const result = await templatePreviewApi.archiveAssets() as { assets: ArchiveAsset[] }
    if (!current()) return
    archiveAssets.value = result.assets
  }
  catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '归档列表读取失败' }
}
async function changeArchiveState(asset: ArchiveAsset, state: string) {
  const current = captureOperation()
  if (!current()) return
  if (state === 'trashed' && !window.confirm(`撤回 ${asset.name}？原件保留，可恢复；存在分类依赖时不能撤回。`)) return
  try {
    const form = new FormData(); form.append('state', state)
    await templatePreviewApi.setArchiveAssetState(asset.id, form)
    if (!current()) return
    await loadArchiveAssets()
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '归档状态更新失败' }
}
async function recoverArchive(versionId: string) {
  const current = captureOperation()
  if (!current()) return
  try {
    await templatePreviewApi.recoverArchiveVersion(versionId, new FormData())
    if (!current()) return
    await loadArchiveAssets()
  }
  catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '核对失败，未修改原件' }
}
function chooseArchiveVersion(assetId: string, event: Event) {
  if (!alive || busy.value) return
  const input = event.target as HTMLInputElement
  const chosen = input.files?.[0]
  if (!chosen) return
  input.value = ''
  versionUploads.value[assetId] = { file: chosen, requestKey: crypto.randomUUID() }
}
async function appendArchiveVersion(asset: ArchiveAsset) {
  const current = captureOperation()
  if (!current()) return
  const selected = versionUploads.value[asset.id]
  if (!selected) return
  busy.value = true; error.value = ''
  try {
    const form = new FormData(); form.append('file', selected.file); form.append('request_key', selected.requestKey)
    if (!await authorizeLegacyFile(form, selected.file, current)) return
    await templatePreviewApi.appendArchiveVersion(asset.id, form)
    if (!current()) return
    delete versionUploads.value[asset.id]
    await loadArchiveAssets()
  } catch (err) { if (!current()) return; error.value = (err instanceof Error ? err.message : '版本写入失败') + '；结果未知时请先查看档案，勿重新选择文件重复提交。' }
  finally { if (current()) busy.value = false }
}
async function downloadArchiveVersion(versionId: string, name: string) {
  const current = captureOperation()
  if (!current()) return
  try {
    const response = await templatePreviewApi.downloadArchiveVersion(versionId)
    if (!current()) return
    const blob = await response.blob()
    if (!current()) return
    const url = URL.createObjectURL(blob); const link = document.createElement('a')
    link.href = url; link.download = name; link.click(); URL.revokeObjectURL(url)
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '原件读取失败' }
}
async function classifyArchiveVersion(versionId: string, name: string, expectedClassificationId?: string) {
  if (busy.value) return
  if (expectedClassificationId && !window.confirm("重新分类将保留原件及历史分类、审计，不会调用模型。继续？")) return
  const current = captureOperation()
  if (!current()) return
  busy.value = true; error.value = ''
  try {
    const form = new FormData()
    if (expectedClassificationId) {
      form.append('reclassify', 'true'); form.append('expected_classification_id', expectedClassificationId)
    }
    const archived = archiveAssets.value.flatMap(asset => asset.versions).find(version => version.id === versionId)
    if (/\.xls$/i.test(name) && (!archived?.classification_id || expectedClassificationId)) {
      if (!confirmLegacyScope(form, name, archived?.sha256 || '', current)) return
    }
    const item = await templatePreviewApi.classifyArchiveVersion(versionId, form) as Classification
    if (!current()) return
    resetSelectionState()
    if (!item.classification_id) throw new Error("分类来源标识缺失")
    const response = await templatePreviewApi.downloadClassificationSource(item.classification_id)
    if (!current()) return
    const blob = await response.blob()
    if (!current()) return
    selectedFilesCurrent = captureAuthSession(); selectionEpoch += 1
    files.value = [new File([blob], name.replace(/\.xls$/i, ".xlsx"), { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' })]
    classifications.value = [item]; selectFile(0); await loadArchiveAssets()
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '分类失败，请查看档案后核对' }
  finally { if (current()) busy.value = false }
}
function selectFile(index: number) {
  if (classifications.value[index]?.status !== 'classified') return
  file.value = files.value[index]
  selectedPrintArea.value = false
  publishToTenant.value = false; selectedSliceKey.value = ''
  name.value = file.value.name.replace(/\.xlsx$/i, '')
  const firstSheet = classifications.value[index]?.sheets.find(sheet => processableSheet(sheet) && sheet.regions.length)
  selectedRegion.value = firstSheet?.regions[0] ? `${firstSheet.sheet} / ${firstSheet.regions[0].range}` : ''
  selectedRegionCoordinates.value = firstSheet?.regions[0] ? { sheet: firstSheet.sheet, range: firstSheet.regions[0].range } : null
  selectedRegionNeedsChoice.value = !firstSheet
  resetReview()
  emit('stage', classifications.value[index].confirmed ? 'cleaning' : 'fragments')
}
function selectRegion(i: number, j: number, k: number) {
  const target = classifications.value[i]?.sheets[j]
  if (busy.value || !target || !processableSheet(target) || !target.regions[k]) return
  const neededChoice = selectedRegionNeedsChoice.value
  if (file.value !== files.value[i]) selectFile(i)
  const sheet = classifications.value[i].sheets[j]
  selectedRegion.value = `${sheet.sheet} / ${sheet.regions[k].range}`
  selectedRegionCoordinates.value = { sheet: sheet.sheet, range: sheet.regions[k].range }
  selectedRegionNeedsChoice.value = false
  if (neededChoice) classificationNotice.value = classifications.value[i].confirmed ? '' : '已选择新的文档片段，请再次确认分类和续表关系后清理。'
  selectedPrintArea.value = false
  resetReview()
  publishToTenant.value = false; selectedSliceKey.value = ''
  if (props.archiveOnSelect) name.value = `${file.value?.name.replace(/\.xlsx$/i, '')} · ${sheet.sheet} ${sheet.regions[k].range}`
  emit('stage', classifications.value[i].confirmed ? 'cleaning' : 'fragments')
}
function splitRegion(item: Classification, sheet: ClassificationSheet, region: ClassificationRegion) {
  const ranges = (region.splitDraft || '').split(/\r?\n/).map((value) => value.trim().toUpperCase()).filter(Boolean)
  if (ranges.length < 2 || ranges.length > 200 || ranges.some((value) => !/^[A-Z]{1,3}[1-9]\d*:[A-Z]{1,3}[1-9]\d*$/.test(value))) {
    error.value = '请逐行填写 2 至 200 个完整区域，如 A1:F12；拆分须完整覆盖原片段，不能重叠或切断合并单元格。'
    return
  }
  sheet.regions.splice(sheet.regions.indexOf(region), 1, ...ranges.map((range) => ({ ...region, range,
    original_range: region.original_range || region.range, labels: [...region.labels], modified: true, splitDraft: undefined })))
  item.confirmed = false; item.fragment_links = undefined; item.logical_documents = []; item.confirmed_document_count = null
  selectedRows.value = []; review.value = null; proposals.value = []; publishToTenant.value = false
  classificationNotice.value = '片段边界已编辑，须提交分类核对；服务端校验通过后，还需重新核对新片段与续表关系并再次确认。'
  error.value = ''
  const i = classifications.value.indexOf(item), j = item.sheets.indexOf(sheet)
  selectRegion(i, j, sheet.regions.findIndex((entry) => entry.original_range === (region.original_range || region.range)))
}
function toggleLabel(sheet: ClassificationRegion, label: string, checked: boolean) {
  sheet.modified = true
  for (const item of classifications.value) if (item.sheets.some((entry) => entry.regions.includes(sheet))) invalidateClassification(item)
  const next = new Set(sheet.labels)
  if (checked) next.add(label)
  else next.delete(label)
  if (label === 'unknown' && checked) { sheet.labels = ['unknown']; return }
  if (checked) next.delete('unknown')
  sheet.labels = [...next]; if (!sheet.labels.length) sheet.labels = ['unknown']
}
function changeRegionRange(region: ClassificationRegion, sheet: ClassificationSheet, value: string) {
  value = normalizeRegionRange(value)
  const oldRange = region.range
  if (!region.original_range) region.original_range = oldRange
  region.range = value; region.modified = true
  for (const item of classifications.value) if (item.sheets.includes(sheet)) invalidateClassification(item)
  if (selectedRegionCoordinates.value?.sheet === sheet.sheet && selectedRegionCoordinates.value.range === oldRange) {
    selectedRegionCoordinates.value = { sheet: sheet.sheet, range: value }
    selectedRegion.value = `${sheet.sheet} / ${value}`
  }
}
function normalizeRegionRange(value: string) {
  const match = value.trim().match(/^\$?([a-z]{1,3})\$?([1-9]\d*)\s*:\s*\$?([a-z]{1,3})\$?([1-9]\d*)$/i)
  return match ? `${match[1].toUpperCase()}${match[2]}:${match[3].toUpperCase()}${match[4]}` : value
}
function alignConfirmedSelection(item: Classification) {
  const index = classifications.value.indexOf(item)
  if (index < 0 || !file.value || index !== files.value.indexOf(file.value)) return
  const previous = selectedRegionCoordinates.value
  const matches = previous ? item.sheets.filter(sheet => sheet.sheet === previous.sheet).flatMap(sheet =>
    sheet.regions.filter(region => normalizeRegionRange(region.range) === normalizeRegionRange(previous.range))
      .map(region => ({ sheet: sheet.sheet, range: region.range }))) : []
  resetReview()
  selectedPrintArea.value = false
  publishToTenant.value = false
  if (matches.length === 1) {
    selectedRegionCoordinates.value = matches[0]
    selectedRegion.value = `${matches[0].sheet} / ${matches[0].range}`
    selectedRegionNeedsChoice.value = false
  } else if (previous || props.archiveOnSelect || selectedRegionNeedsChoice.value) {
    selectedRegionCoordinates.value = null; selectedRegion.value = ''; selectedRegionNeedsChoice.value = true
    classificationNotice.value = `${item.confirmed ? '' : `${classificationNotice.value} `}当前所选片段已变化，请从确认后的文档片段中重新选择，再预览清理候选。`
  }
}
function applyBatchLabel() {
  classifications.value.forEach((item, i) => item.sheets.forEach((sheet, j) => sheet.regions.forEach((region, k) => {
    if (selectedRows.value.includes(`${i}:${j}:${k}`)) { region.labels = [batchLabel.value]; region.modified = true; invalidateClassification(item) }
  })))
}
function invalidateClassification(item: Classification) {
  item.confirmed = false
  if (item === classifications.value[files.value.indexOf(file.value as File)]) {
    review.value = null; proposals.value = []; publishToTenant.value = false
    emit('stage', 'fragments')
  }
}
async function reconcileCheckpoint(item: Classification, current: () => boolean) {
  try {
    const result = await templatePreviewApi.recentClassifications() as { files: RecentClassification[] }
    if (!current()) return
    const saved = result.files.find(entry => entry.classification_id === item.classification_id && !!item.sha256 && entry.sha256 === item.sha256 && entry.latest?.version === item.version)
    const checkpoint = saved?.checkpoint
    if (checkpoint && checkpoint.version === item.version && ['ready', 'paused', 'failed', 'inflight'].includes(checkpoint.phase)) item.checkpoint = checkpoint
  } catch { /* Keep the unknown-outcome lock when the persisted state cannot be verified. */ }
}
async function recoverSavedAnswer() {
  const current = captureFileOperation(), item = currentClassification.value
  if (!current() || busy.value || !item?.classification_id || !item.version || item.checkpoint?.phase !== 'failed') return
  busy.value = true; error.value = ''
  try {
    const form = new FormData(); form.append('version', item.version)
    const result = await templatePreviewApi.recoverClassificationAnswer(item.classification_id, form) as { checkpoint: Checkpoint; can_slice?: boolean }
    if (!current()) return
    item.checkpoint = result.checkpoint
    delete analysisErrors.value[item.classification_id]
    archiveProgress.value = `已核验保存的回答，完成 ${result.checkpoint.completed}/${result.checkpoint.total} 批；未重新调用模型。${result.can_slice === false ? '模型表示不能自动切片，需人工核对。' : ''}`
  } catch (err) { if (current()) error.value = err instanceof Error ? err.message : '保存的回答无法恢复，请人工核对。' }
  finally { if (current()) busy.value = false }
}
async function analyzeClassifications(retryItem?: Classification, extendBudget = false, pipeline = false) {
  const current = captureFileOperation()
  if (!current() || busy.value) return
  if (retryItem && (retryItem.checkpoint?.phase !== 'failed' || ((retryItem.checkpoint.calls_in_round ?? 0) >= retryItem.checkpoint.max_calls && !extendBudget))) return
  busy.value = true; error.value = ''; if (!pipeline) cancelAnalysis.value = false
  const selectedFile = currentClassification.value
  const pending = classifications.value.filter((item) => (!pipeline || item === selectedFile) && item.status === 'classified' && item.model_status !== 'returned' && (pipeline || !item.confirmed) && item.checkpoint?.phase !== 'inflight' && (retryItem ? item === retryItem : item.checkpoint?.phase !== 'failed'))
  try {
    for (const [index, item] of pending.entries()) {
      if (cancelAnalysis.value) break
      analysisProgress.value = `模型分析 ${index + 1}/${pending.length}：${item.name}`
      try {
        if (!item.classification_id || !item.version) throw new Error('分类来源或版本缺失，请重新分类')
        const pausedProgress = new Set<string>()
        while (!cancelAnalysis.value) {
          const form = new FormData(); form.append('version', item.version)
          form.append('auto_group', 'true')
          const result = await templatePreviewApi.analyzeClassification(item.classification_id, form) as { phase?: string; checkpoint?: Checkpoint; version: string; sheets: ClassificationSheet[]; model_status: string; budget?: Classification['budget']; suggested_documents?: SuggestedDocument[]; suggested_document_count?: number | null; fragment_links?: FragmentLinks; coverage: Classification['coverage']; input_messages?: unknown[]; input_summaries?: unknown[] }
          if (!current()) return
          if (result.phase === 'inflight') {
            analysisProgress.value = `${item.name}：上一请求仍在处理，稍后自动查询`
            await new Promise((resolve) => setTimeout(resolve, 15_000))
            continue
          }
          if (result.phase === 'pending' || result.phase === 'paused') {
            item.checkpoint = result.checkpoint
            analysisProgress.value = `${item.name}：已完成 ${result.checkpoint?.completed}/${result.checkpoint?.total} 批`
            if (pipeline) archiveProgress.value = `${analysisProgress.value}，正在继续处理…`
            if (result.phase === 'paused') {
              const completed = result.checkpoint?.completed
              const progress = JSON.stringify([completed, result.checkpoint?.repair_rounds ?? 0])
              if (!pipeline || typeof completed !== 'number' || pausedProgress.has(progress)) break
              pausedProgress.add(progress)
              analysisProgress.value = `${item.name}：已完成 ${completed}/${result.checkpoint?.total} 批，正在继续处理`
            } else if (retryItem && !pipeline) break
            continue
          }
          const previousSheets = item.sheets
          item.checkpoint = null; item.version = result.version; item.sheets = result.sheets.map(sheet => {
            const source = previousSheets.find(entry => entry.sheet === sheet.sheet)
            return { ...sheet, sheet_state: source?.sheet_state || sheet.sheet_state, processable: source?.processable === false ? false : sheet.processable, processing_message: sheet.processing_message || source?.processing_message }
          }); item.model_status = result.model_status; item.budget = result.budget; item.suggested_documents = result.suggested_documents; item.suggested_document_count = result.suggested_document_count; item.fragment_links = result.fragment_links; item.coverage = result.coverage; item.input_messages = result.input_messages; item.input_summaries = result.input_summaries; item.confirmed = false
          if (!cancelAnalysis.value) await loadAutoSlices(item, current)
          break
        }
      } catch (err) { if (!current()) return;
        const message = err instanceof Error ? err.message : '分析失败'
        const key = item.classification_id || item.name
        analysisErrors.value[key] = message
        item.checkpoint = { phase: 'inflight', version: item.version || '', completed: item.checkpoint?.completed || 0, total: item.checkpoint?.total || 0, max_calls: item.checkpoint?.max_calls || 1, message: '结果未知，不可重发；需人工核对服务端记录' }
        await reconcileCheckpoint(item, current)
        if (!current()) return
        if (item.checkpoint?.phase === 'inflight') analysisErrors.value[key] += '；请求结果可能未知，请查看已保存分类核对，勿重复发送'
      }
    }
    analysisProgress.value = cancelAnalysis.value ? '已停止后续批次；当前请求可能已完成，请查看已保存分类。' : classifications.value.some((item) => item.checkpoint?.phase === 'inflight') ? '部分请求结果未知，不可重发，需人工核对。' : classifications.value.some((item) => item.checkpoint?.phase === 'paused') ? '本轮预算已用完；可再次点击模型分析继续剩余批次。' : '本轮分析结束。'
    selectedRows.value = []
    const index = files.value.indexOf(file.value as File)
    if (index >= 0) selectFile(index)
  } finally { if (current()) busy.value = false }
}
async function loadAutoSlices(item: Classification, current: () => boolean) {
  const id = item.classification_id, version = item.version
  if (!id || !version || !current()) return
  delete autoSlices.value[id]
  try {
    const generated = await templatePreviewApi.autoSlices(id, version, true) as { slices: AutoSlice[] }
    if (!current()) return
    if (!Array.isArray(generated.slices) || generated.slices.some(slice => !sliceIdentity(slice))) throw new Error('切片清单缺少来源标识')
    autoSlices.value[id] = { version, slices: generated.slices }
    delete analysisErrors.value[id]
  } catch (err) {
    if (current()) analysisErrors.value[id] = err instanceof Error ? `裁切失败：${err.message}` : '裁切失败，请检查模型边界及依赖'
  }
}
async function reloadAutoSlices(item: Classification) {
  const current = captureFileOperation()
  if (busy.value || !current() || item.model_status !== 'returned') return
  busy.value = true
  try { await loadAutoSlices(item, current) }
  finally { if (current()) busy.value = false }
}
async function previewAutoSlice(index: number, slice: AutoSlice) {
  if (busy.value) return
  const source = classifications.value[index]
  if (!source || !processableSlice(source, slice)) { error.value = '此切片包含隐藏或不可处理的工作表，或模型尚未确定完整关系；原件不变。'; return }
  if (file.value !== files.value[index]) selectFile(index)
  const item = classifications.value[index]
  const key = JSON.stringify([item?.classification_id, item?.version, slice.index, sliceIdentity(slice)])
  if (selectedSliceKey.value !== key) { selectedSliceKey.value = key }
  name.value = slice.filename.replace(/\.xlsx$/i, '')
  await preview(slice)
}
/**
 * 单份文档生成带绝对上限：一份文件生成过久时不再阻塞同批其他文件，
 * 结果标记为未知并交由服务端记录核对，不重复调用模型。
 */
async function generateWithDeadline(doc: ReviewedDocument) {
  let timer: ReturnType<typeof setTimeout> | null = null
  const expired = new Promise<boolean>((resolve) => { timer = setTimeout(() => resolve(true), GENERATE_TIMEOUT_MS) })
  const settled = documentWorkspace.generate(doc).then(() => false, () => false)
  const timedOut = await Promise.race([settled, expired])
  if (timer) clearTimeout(timer)
  if (timedOut && !doc.review && !doc.error) {
    doc.unknown = true
    doc.error = `生成超过 ${Math.round(GENERATE_TIMEOUT_MS / 60000)} 分钟未返回，已跳过并继续处理其余文件；服务端结果稍后可核对。`
  }
}
async function runModelPipeline(extendBudget = false) {
  const current = captureFileOperation(), item = currentClassification.value
  const source = file.value
  if (!current() || busy.value || !item?.classification_id || !modelFlow.value || !source) return
  if (item.checkpoint?.phase === 'inflight') {
    error.value = '上次平台模型请求结果未知，不可重复发送；请核对服务端记录。'; return
  }
  if (needsNewModelRound(item) && !extendBudget) {
    error.value = '本轮处理已暂停，点击继续处理可开始下一轮。'; return
  }
  if (item.model_status !== 'returned') {
    archiveProgress.value = '正在进行平台模型分类与文档切片…'
    await analyzeClassifications(item.checkpoint?.phase === 'failed' ? item : undefined, extendBudget, true)
  } else if (!autoSlices.value[item.classification_id] || autoSlices.value[item.classification_id].version !== item.version) {
    busy.value = true
    try { await loadAutoSlices(item, current) }
    finally { if (current()) busy.value = false }
  }
  if (!current()) return
  if (cancelAnalysis.value) { archiveProgress.value = '已停止后续处理。'; return }
  if (cancelAnalysis.value || item.model_status !== 'returned' || analysisErrors.value[item.classification_id]) {
    error.value = analysisErrors.value[item.classification_id] || item.checkpoint?.message || '平台模型分类未完成，请继续或核对后重试。'
    archiveProgress.value = '平台模型分类或切片未完成，尚未生成模板候选。'
    return
  }
  const stored = autoSlices.value[item.classification_id]
  const slices = stored?.version === item.version ? stored.slices.filter(slice => processableSlice(item, slice)) : []
  documentWorkspace.prune(item.classification_id, item.version!, slices)
  const documents = slices.map(slice => documentWorkspace.register(item.classification_id!, item.version!, slice as DocumentSlice, source))
  let representatives = documents
  if (documents.length > 1) {
    archiveProgress.value = '正在识别可复用模板，原始单据均会保留。'
    try {
      const result = await templatePreviewApi.templateFamilies(item.classification_id, item.version!) as { families: TemplateFamily[] }
      if (!current() || cancelAnalysis.value) return
      const indexes = stored?.slices.map(slice => slice.index) || []
      const members = result.families.flatMap(family => family.members)
      if (members.length !== indexes.length || new Set(members).size !== indexes.length || members.some(index => !indexes.includes(index))) throw new Error('模板复用结果不完整')
      templateFamilies.value[item.classification_id] = { version: item.version!, families: result.families }
      representatives = result.families.map(family => documents.find(doc => family.members.includes(doc.slice.index))).filter((doc): doc is ReviewedDocument => !!doc)
    } catch {
      if (!current() || cancelAnalysis.value) return
      delete templateFamilies.value[item.classification_id]
      archiveProgress.value = '模板复用分析未完成；可选择单份文档生成，原始单据均已保留。'
      return
    }
  }
  for (const doc of representatives) {
    if (!current() || cancelAnalysis.value) return
    archiveProgress.value = `正在生成：${doc.displayName}`
    await generateWithDeadline(doc)
    if (current() && doc.review) emit('stage', 'template')
    if (doc.error || doc.unknown) break
  }
  if (current() && cancelAnalysis.value) { archiveProgress.value = '已停止后续处理。'; return }
  if (current()) archiveProgress.value = representatives.some(doc => !doc.review || !!doc.error || doc.unknown) ? '部分模板未完成，请核对。' : representatives.length ? '模板已生成。' : '未识别到可处理模板。'
}
async function downloadAutoSlice(item: Classification, slice: AutoSlice) {
  const current = captureFileOperation()
  if (!current()) return
  if (!item.classification_id || !item.version || autoSlices.value[item.classification_id]?.version !== item.version) return
  try {
    const response = await templatePreviewApi.downloadAutoSlice(item.classification_id, item.version, slice.index)
    if (!current()) return
    const blob = await response.blob()
    if (!current()) return
    const url = URL.createObjectURL(blob); const link = document.createElement('a')
    link.href = url; link.download = slice.filename; link.click(); URL.revokeObjectURL(url)
  } catch (err) { if (current()) error.value = err instanceof Error ? err.message : '下载失败' }
}
async function confirmClassifications() {
  const current = captureFileOperation()
  if (!current() || busy.value) return
  busy.value = true; error.value = ''
  try {
    for (const item of classifications.value) {
      if (item.status !== 'classified') continue
      if (!item.classification_id || !item.version) throw new Error('分类来源或版本缺失，请重新分类')
      if (item.confirmed) continue
      const labels = item.sheets.flatMap((sheet) => sheet.regions.map((region) => ({ sheet: sheet.sheet, original_range: region.original_range || region.range, range: region.range, labels: region.labels })))
      const links = item.sheets.some((sheet) => sheet.regions.some((region) => region.modified)) ? [] : (item.fragment_links?.items || []).filter((link) => link.selected).map(({ sheet, first, second }) => ({ sheet, first, second }))
      const form = new FormData(); form.append('version', item.version); form.append('labels_json', JSON.stringify(labels)); form.append('links_json', JSON.stringify(links)); form.append('independent_confirmed', String(!!item.independent_confirmed))
      const result = await templatePreviewApi.confirmClassification(item.classification_id, form) as { message?: string; version: string; confirmed: boolean; sheets: ClassificationSheet[]; fragment_links?: FragmentLinks; logical_documents?: LogicalDocument[]; confirmed_document_count?: number | null; document_count_status?: string; coverage?: Classification['coverage'] }
      if (!current()) return
      item.version = result.version; item.confirmed = result.confirmed; item.sheets = result.sheets; item.fragment_links = result.fragment_links; item.logical_documents = result.logical_documents; item.confirmed_document_count = result.confirmed_document_count; item.document_count_status = result.document_count_status; item.coverage = result.coverage
      if (!result.confirmed) classificationNotice.value = result.message || '拆分已保存。请核对新的文档片段和续表关系，再次确认后才能清理模板。'
      alignConfirmedSelection(item)
    }
    if (classificationConfirmed.value && previewSelectionReady.value) {
      classificationNotice.value = ''
      emit('stage', 'cleaning')
    }
    else emit('stage', 'fragments')
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '分类确认失败，请刷新后重试' }
  finally { if (current()) busy.value = false }
}
async function loadRecentClassifications() {
  const current = captureOperation()
  if (!current()) return
  busy.value = true; error.value = ''
  try {
    const result = await templatePreviewApi.recentClassifications() as { files: typeof recentClassifications.value }
    if (!current()) return
    recentClassifications.value = result.files
  }
  catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '分类记录读取失败' }
  finally { if (current()) busy.value = false }
}
async function restoreClassification(item: RecentClassification) {
  if (busy.value) return
  const current = captureOperation()
  if (!current()) return
  if ((!item.archive_version_id && files.value.length !== 1) || !item.latest) return
  busy.value = true; error.value = ''
  try {
    if (item.archive_version_id) {
      const response = await templatePreviewApi.downloadClassificationSource(item.classification_id)
      if (!current()) return
      const blob = await response.blob()
      if (!current()) return
      selectedFilesCurrent = captureAuthSession(); selectionEpoch += 1
      files.value = [new File([blob], item.name, { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' })]
      archiveKeys.value = [crypto.randomUUID()]
    }
    if (!globalThis.crypto?.subtle) throw new Error('当前环境不能校验文件哈希，请使用安全连接')
    const source = await files.value[0].arrayBuffer()
    if (!current()) return
    const digest = await globalThis.crypto.subtle.digest('SHA-256', source)
    if (!current()) return
    const sha = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
    if (sha !== item.sha256) throw new Error('所选文件与分类来源不一致')
    classifications.value = [{ name: files.value[0].name, status: 'classified', sha256: sha,
      classification_id: item.classification_id, ...item.latest, conversion_receipt: item.conversion_receipt ?? item.latest.conversion_receipt, usage_restrictions: item.usage_restrictions ?? item.latest.usage_restrictions, checkpoint: item.checkpoint, template_write_state: item.template_write_state }]
    autoSlices.value = {}; analysisErrors.value = {}
    selectFile(0)
    if (item.latest.model_status === 'returned') await loadAutoSlices(classifications.value[0], current)
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '恢复分类失败' }
  finally { if (current()) busy.value = false }
}
function retrySelectedPrintArea() {
  if (!props.archiveOnSelect || busy.value || !file.value || !classificationConfirmed.value || !previewSelectionReady.value) return
  if (!error.value.includes('请明确选择所选片段作为派生打印区域')) return
  selectedPrintArea.value = true
  void preview()
}
async function preview(slice?: AutoSlice) {
  if (busy.value) return
  if (props.archiveOnSelect && blockedCandidateKeys.value.includes(selectedSliceKey.value)) {
    error.value = '上次模型候选请求结果未知，请先核对服务端记录，勿重复提交。'
    archiveProgress.value = '候选处理结果待核对，未重复发送。'
    return
  }
  const current = captureFileOperation()
  if (!current()) return
  if (!file.value || (!slice && (!classificationConfirmed.value || !previewSelectionReady.value))) return
  if (props.archiveOnSelect && (!modelFlow.value || !slice)) {
    error.value = '请先完成模型分类并选择文档片段。'
    return
  }
  resetReview()
  busy.value = true
  error.value = ''
  if (props.archiveOnSelect) archiveProgress.value = '正在生成候选模板…'
  try {
    const form = new FormData()
    form.append('file', file.value)
    const selectedFile = classifications.value[files.value.indexOf(file.value)]
    if (/\.(xls|docx)$/i.test(file.value.name)) {
      if (!selectedFile?.classification_id) throw new Error('转换原件必须先通过归档分类')
      const response = await templatePreviewApi.downloadClassificationSource(selectedFile.classification_id)
      if (!current()) return
      const blob = await response.blob()
      if (!current()) return
      form.set('file', new File([blob], file.value.name.replace(/\.(xls|docx)$/i, '.xlsx'), { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }))
    }
    if (slice) {
      const available = selectedFile?.classification_id && selectedFile.version && autoSlices.value[selectedFile.classification_id]
      if (!available || available.version !== selectedFile.version || !available.slices.some(item => item.index === slice.index && sliceIdentity(item) === sliceIdentity(slice))) throw new Error('裁切结果已变化，请重新选择')
      form.append('classification_id', selectedFile.classification_id!); form.append('classification_version', selectedFile.version!)
      form.append('auto_slice_index', String(slice.index))
    } else if (selectedFile?.classification_id && selectedFile.version && selectedRegionCoordinates.value) {
      form.append('classification_id', selectedFile.classification_id); form.append('classification_version', selectedFile.version)
      form.append('region_sheet', selectedRegionCoordinates.value.sheet); form.append('region_range', selectedRegionCoordinates.value.range)
      form.append('print_area_mode', selectedPrintArea.value ? 'selected' : 'source')
    }
    const result = await templatePreviewApi.reviewExcel(form) as Review
    if (!current()) return
    if (props.archiveOnSelect && result.proposal.model.status !== 'returned') throw new Error('模型连接异常：模型未返回有效候选，请核对服务端处理记录后重试。')
    proposals.value = result.versions?.length ? result.versions : [result.proposal]
    selectedVersion.value = proposals.value.length - 1
    candidateIndex.value = initialOptionalTemplateIndex(props.archiveOnSelect)
    review.value = result
    if (props.archiveOnSelect) archiveProgress.value = '平台模型候选已生成，请核对。'
    emit('stage', 'template')
  } catch (err) {
    if (!current()) return
    const data = modelFailureState(err)
    const outcomeUnknown = modelOutcomeUnknown(err)
    if (props.archiveOnSelect && outcomeUnknown && !blockedCandidateKeys.value.includes(selectedSliceKey.value)) blockedCandidateKeys.value.push(selectedSliceKey.value)
    error.value = err instanceof Error ? err.message : '模型连接异常，候选生成未完成'
    if (props.archiveOnSelect) archiveProgress.value = outcomeUnknown ? '候选处理结果待核对，请先查看服务端记录，勿重复提交。' : data?.retryable === false ? '候选生成未完成，请先修复上述状态后重新登录核实。' : '候选生成未完成，可点击所选单据重新生成。'
  }
  finally { if (current()) busy.value = false }
}
function canCommitSelectedTemplate() {
  if (busy.value || !file.value || !review.value || !name.value.trim() || !proposal.value) return false
  if (!Number.isInteger(candidateIndex.value) || !proposal.value.candidates[candidateIndex.value]) return false
  if (props.archiveOnSelect && proposal.value.model.status !== 'returned') return false
  if (selectedVersion.value !== proposals.value.length - 1) return false
  if (proposal.value.result_previews?.length !== 3) return false
  if (review.value.selected_region?.selection_basis !== 'model_group' && (!classificationConfirmed.value || !previewSelectionReady.value)) return false
  return true
}
function pickCandidate(index: number) {
  const next = pickOptionalTemplate(proposal.value?.candidates.length || 0, index, busy.value)
  if (next === null) return
  candidateIndex.value = next
  closeCandidatePicker()
  if (props.archiveOnSelect) void nextTick(() => candidateCapsule.value?.focus({ preventScroll: true }))
}
async function save() {
  const privateIntake = props.archiveOnSelect
  if (busy.value) return
  if (!privateIntake && !publishToTenant.value) return
  if (!privateIntake && publicationRestricted.value) {
    publishToTenant.value = false
    error.value = '仅数据/模板测试；打印版式未验证，不可发布企业模板库。'
    return
  }
  const current = captureFileOperation()
  if (!current()) return
  if (!canConfirmIntake.value) return
  busy.value = true
  error.value = ''
  try {
    const form = new FormData()
    form.append('name', name.value.trim())
    form.append('publish_to_tenant', privateIntake ? 'false' : String(publishToTenant.value))
    form.append('private_intake', privateIntake ? 'true' : 'false')
    form.append('intake_run_id', intakePlan.value!.run_id)
    form.append('preview_revision', intakePlan.value!.business.preview_revision!)
    form.append('valid_rows_only', String(Number(intakePlan.value?.business?.summary?.error || 0) > 0))
    form.append('review_id', review.value!.review_id)
    form.append('proposal_version', proposal.value.version)
    form.append('candidate_id', proposal.value.candidates[candidateIndex.value].id)
    form.append('selections', JSON.stringify(selected.value))
    if (currentComposerNote.value) form.append('composer_note', currentComposerNote.value)
    const result = await templatePreviewApi.saveReviewedExcel(form) as { template_id: string; reused?: boolean }
    if (!current()) return
    savedId.value = result.template_id
    savedReused.value = result.reused === true
    const ingest = (result as { auto_ingest?: { success?: boolean; error?: string; batch_id?: string; status?: string; kb_progress?: { pct?: number }; business_progress?: { pct?: number } } }).auto_ingest
    if (ingest?.batch_id) {
      kbProgress.value = ingest.kb_progress || { stage: 'queued', pct: 0, message: '排队写入知识库' }
      businessProgress.value = ingest.business_progress || { stage: 'queued', pct: 0, message: '排队写入业务域' }
      savedModelStatus.value = ingest.status === 'awaiting_approval'
        ? `已提交审批工作台，通过后才会写入（批次 ${ingest.batch_id}）。`
        : `正在自动入库（批次 ${ingest.batch_id}，状态 ${autoIngestStatusLabel(ingest.status)}）…`
      startIngestPoll(String(ingest.batch_id))
    } else if (ingest?.success === false) {
      savedModelStatus.value = ingest.error === 'confirmation_required' ? '仅模板已保存；知识与业务入库尚未确认，因此未启动。' : ingest.error === 'outcome_unknown' ? '模板已保存，入库回执尚未确认；请到审批工作台核对，勿重复提交。' : '模板已保存，但自动入库未能启动；请到审批工作台核对批次，勿重复提交。'
    } else {
      savedModelStatus.value = proposal.value.candidates[candidateIndex.value].id.startsWith('model_') ? '已选择模型建议，并以本次确认的清理范围保存。' : '本次保存使用规则或人工选择。'
    }
    review.value = null
    emit('saved')
  } catch (err) { if (!current()) return; error.value = `${err instanceof Error ? err.message : '保存失败'}；如果结果未知，请先核对模板库和分类记录，勿重复提交。` }
  finally { if (current()) busy.value = false }
}
async function refine() {
  const current = captureFileOperation()
  if (!current()) return
  if (busy.value || !file.value || !review.value || !proposal.value || selectedVersion.value !== proposals.value.length - 1 || !feedback.value.trim()) return
  const feedbackKey = JSON.stringify([review.value.review_id, proposal.value.version])
  if (props.archiveOnSelect && blockedFeedbackKeys.value.includes(feedbackKey)) {
    error.value = '上次模型整理请求结果未知，请先核对服务端记录，勿重复发送；要求草稿已保留。'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const form = new FormData()
    form.append('review_id', review.value.review_id)
    form.append('parent_version', proposal.value.version)
    form.append('feedback', feedback.value.trim())
    form.append('current', JSON.stringify(selected.value))
    const result = await templatePreviewApi.refineReviewedExcel(form) as { proposal: Proposal }
    if (!current()) return
    proposals.value.push(result.proposal)
    selectedVersion.value = proposals.value.length - 1
    candidateIndex.value = initialOptionalTemplateIndex(props.archiveOnSelect)
    return true
  } catch (err) {
    if (!current()) return
    if (props.archiveOnSelect && modelOutcomeUnknown(err) && !blockedFeedbackKeys.value.includes(feedbackKey)) blockedFeedbackKeys.value.push(feedbackKey)
    error.value = err instanceof Error ? err.message : '模型不可用，原候选未改变'
  }
  finally { if (current()) busy.value = false }
}
async function download(id: string) {
  const current = captureOperation()
  if (!current()) return
  busy.value = true
  error.value = ''
  try {
    const response = await templatePreviewApi.downloadReviewedExcel(id)
    if (!current()) return
    const blob = await response.blob()
    if (!current()) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${name.value || '模板'}.xlsx`
    link.click()
    URL.revokeObjectURL(url)
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '下载失败' }
  finally { if (current()) busy.value = false }
}
async function downloadCandidate(index: number) {
  const current = captureFileOperation()
  if (!current()) return
  if (!review.value) return
  busy.value = true
  error.value = ''
  try {
    const response = await templatePreviewApi.downloadReviewedCandidate(review.value.review_id, proposal.value.version, proposal.value.candidates[index].id)
    if (!current()) return
    const blob = await response.blob()
    if (!current()) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url; link.download = `候选模板-${index + 1}.xlsx`; link.click(); URL.revokeObjectURL(url)
  } catch (err) { if (!current()) return; error.value = err instanceof Error ? err.message : '候选下载失败' }
  finally { if (current()) busy.value = false }
}
</script>

<template>

  <section class="reviewed-template reviewed-template--chatlike" aria-label="数据对接导入">
    <div class="elt-intake-feed" aria-live="polite">
      <div v-if="!files.length && !classifications.length" class="elt-intake-empty">
        <p class="elt-intake-empty__title">上传文件，挑选模板</p>
        <p>把文件拖到底部对话框，也可输入整理要求；点「开始处理」后直接处理，在页面内核对候选模板。</p>
        <p class="elt-quiet">已保存的模板请到「模板库」查看管理。</p>
      </div>
      <div v-if="files.length" class="elt-bubble elt-bubble--user">
        已选择 {{ files.length }} 个文件：{{ files.map((item) => item.name).join('、') }}
      </div>
      <div v-if="intakeReport" class="elt-bubble elt-bubble--system elt-intake-report" role="note" aria-label="预检结果">
        <p class="elt-intake-report__summary">预检结果：{{ intakeReport.summary }}</p>
        <details v-if="intakeReport.skipped.length || intakeReport.convertible.length" class="elt-intake-report__details">
          <summary>查看跳过的文件与需转换项</summary>
          <ul>
            <li v-for="(item, reportIndex) in intakeReport.items.filter((entry) => entry.verdict !== 'accepted' || entry.needsConversion)" :key="`intake-${reportIndex}-${item.name}`">{{ item.name }} — {{ item.detail }}</li>
          </ul>
        </details>
      </div>
      <div v-for="(note, noteIndex) in requirementNotes" :key="`req-${noteIndex}`" class="elt-bubble elt-bubble--user">
        整理要求：{{ note }}
      </div>
      <div v-if="archiveProgress || documentWorkLabel" class="elt-bubble elt-bubble--system elt-processing-feedback" :class="{ 'elt-processing-feedback--busy': busy || !!documentWorkLabel }" role="status" :aria-busy="busy || !!documentWorkLabel"><span v-if="busy || documentWorkLabel" class="elt-processing-feedback__spinner" aria-hidden="true"></span><span>{{ documentWorkLabel || archiveProgress }}</span></div>
      <div v-if="archiveOnSelect" class="classification-results" data-table-structure>
        <template v-for="(item, i) in classifications" :key="`structure-${i}`">
          <section v-for="sheet in item.sheets" :key="`${i}-${sheet.sheet}`">
            <p><strong>{{ item.name }} / {{ sheet.sheet }}</strong>：{{ sheet.regions.filter(region => region.data_region !== false).length }} 个表格，{{ sheet.regions.filter(region => region.data_region === false).length }} 处排除<span v-if="sheet.table_structure?.cell_coverage">，未归类单元格 {{ sheet.table_structure.cell_coverage.unassigned_cells ?? 0 }}</span></p>
            <p v-for="region in sheet.regions" :key="`${sheet.sheet}-${region.range}-${region.exclusion_role || 'data'}`">{{ region.range }} {{ region.parent_heading }}<small v-if="region.anomaly_reason"> 排除：{{ region.anomaly_reason }}</small></p>
          </section>
        </template>
      </div>
      <div v-if="error" class="elt-bubble elt-bubble--error" role="alert">{{ error }}</div>

      <template v-if="archiveOnSelect">
        <div class="workbook-thread" :class="{ 'workbook-thread--live': workbookReports.length }" :aria-label="workbookReports.length ? '工作情况回报' : '模型识别的模板'">
          <span v-if="workbookReports.length" class="workbook-thread__spine" aria-hidden="true"></span>
          <div class="workbook-node workbook-node--template">
            <span v-if="workbookReports.length" class="workbook-node__dot" aria-hidden="true"></span>
            <div class="workbook-node__body">
              <p v-if="workbookReports.length" class="workbook-node__who">模板导入员</p>
              <div class="reviewed-documents">
                <template v-for="doc in documentWorkspace.documents.value.filter(isFamilyRepresentative)" :key="doc.key">
                  <button type="button" class="reviewed-template__candidate-capsule" :class="{ 'reviewed-template__candidate-capsule--saved': documentWorkspace.saved(doc) }" :data-document-key="doc.key" :aria-label="`${doc.displayName}${doc.typeLabel ? '，' + doc.typeLabel : ''}${documentWorkspace.saved(doc) ? '，已保存' : '，未保存'}`" aria-haspopup="dialog" @click="openDocument(doc)">{{ doc.displayName }}<small v-if="doc.typeLabel">{{ doc.typeLabel }}</small><small v-if="documentPhase(doc)">{{ documentPhase(doc) }}</small></button>
                  <p v-if="documentWorkspace.saved(doc)" class="reviewed-document-work-status" role="status">
                    <template v-if="doc.intakePending">数据库导入员、知识整理员正在分析原件，完成后自动提交入库…</template>
                    <template v-else-if="doc.ingestStatus === 'submitting'">数据库导入员、知识整理员正在提交入库…</template>
                    <template v-else-if="doc.ingestStatus === 'awaiting_approval'">两位员工已提交入库任务，等待审批工作台放行。模板已保存，不代表数据已入库。</template>
                    <template v-else-if="doc.ingestStatus">入库任务：{{ autoIngestStatusLabel(doc.ingestStatus) }}{{ doc.ingestBatchId ? `（${doc.ingestBatchId}）` : '' }}。</template>
                    <span v-if="doc.intakeError" role="alert">{{ doc.intakeError }}</span>
                  </p>
                  <details v-if="relatedDocuments(doc).length > 1"><summary>建议复用 · {{ relatedDocuments(doc).length }} 份原单据</summary><button v-for="related in relatedDocuments(doc)" :key="related.key" type="button" @click="openDocument(related)">{{ related.displayName }}（{{ related.slice.fragments.map(part => `${part.sheet} ${part.range}`).join('、') }}）</button></details>
                </template>
              </div>
            </div>
          </div>
          <WorkbookEmployeeReport v-for="report in workbookReports" :key="report.employee" v-bind="report" />
        </div>
        <div v-if="templatePickerOpen && activeDocument" class="elt-template-picker__layer reviewed-document-picker" @click.self="closeCandidatePicker" @wheel.self.prevent @touchmove.self.prevent>
          <section ref="candidatePickerPanel" class="elt-template-picker__panel" role="dialog" aria-modal="true" :aria-label="activeDocument.displayName" tabindex="-1">
            <header class="elt-template-picker__bar"><h3>{{ activeDocument.displayName }}</h3><button type="button" data-dialog-initial-focus aria-label="关闭可选模板" @click="closeCandidatePicker">关闭</button></header>
            <p v-if="documentPhase(activeDocument)" role="status">{{ documentPhase(activeDocument) }}…</p>
            <p v-if="activeDocument.error" role="alert">{{ activeDocument.error }}</p>
            <button v-if="activeDocument.unknown && !activeDocument.review" type="button" :disabled="!!activeDocument.phase" @click="documentWorkspace.recoverCandidate(activeDocument)">核对候选结果</button>
            <button v-if="activeDocument.error && !activeDocument.unknown && !activeDocument.review" type="button" :disabled="!!activeDocument.phase" @click="documentWorkspace.generate(activeDocument)">重新生成候选</button>
            <template v-if="activeDocument.review && activeDocumentProposal">
              <p v-if="activeDocument.review.usage_restrictions?.length" role="alert">仅数据/模板测试，打印版式未验证。</p>
              <p v-if="activeDocumentProposal.model.truncated || activeDocumentProposal.model.values_truncated" role="alert">模型只检查了部分内容，未检查的单元格可能保留原始数据；保存前请核对候选。</p>
              <p v-if="activeDocumentProposal.model.audit_degraded" role="alert">模型复核未完成，候选可能残留业务数据；保存前请逐项核对。</p>
              <p v-if="activeDocumentProposal.model.batches">已分 {{ activeDocumentProposal.model.batches }} 批分析；请核对候选中的业务内容。</p>
              <div class="reviewed-document-picker__options" role="list" aria-label="三个候选与只读原件">
                <article v-for="index in [-1, 0, 1, 2]" :key="index < 0 ? 'source' : activeDocumentProposal.candidates[index].id" class="reviewed-template__preview reviewed-template__preview--a4" :class="{ 'reviewed-template__preview--selected': index >= 0 && activeDocument.candidateIndex === index, 'reviewed-document-picker__original': index < 0 }" role="listitem" @click="documentOriginalPreview = index < 0; expandedCandidateIndex = index">
                  <button type="button" class="reviewed-template__a4-open" aria-haspopup="dialog" @click.stop="documentOriginalPreview = index < 0; expandedCandidateIndex = index"><span>{{ index < 0 ? '原件（只读）' : activeDocumentProposal.candidates[index].label }}</span><small>放大预览</small></button>
                  <div class="reviewed-template__a4-page" :ref="(el) => bindA4Scale(el, index)"><div class="reviewed-template__a4-scale"><table v-if="documentLayout(index)"><colgroup><col v-for="(width, col) in documentLayout(index)!.widths" :key="col" :style="{ width: `${width * 7}px` }"></colgroup><tbody><tr v-for="(row, rowIndex) in documentLayout(index)!.rows" :key="rowIndex" :style="{ height: `${row.height * 1.333}px` }"><td v-for="cell in row.cells" :key="cell.cell" :rowspan="cell.rowspan" :colspan="cell.colspan" :style="cellStyle(cell)">{{ cell.value }}</td></tr></tbody></table></div></div>
                  <button v-if="index >= 0" type="button" class="reviewed-template__select-candidate" :aria-pressed="activeDocument.candidateIndex === index" :disabled="!!activeDocument.phase || activeDocument.unknown || documentWorkspace.saved(activeDocument)" @click.stop="selectDocumentCandidate(index)">{{ activeDocument.candidateIndex === index ? '已选用' : '选用' }}</button>
                </article>
              </div>
              <p v-if="!documentWorkspace.saved(activeDocument)">预演只核对入库范围，不保存模板或写入业务和知识数据。确认预演结果后，点击「保存模板」可保存并提交入库。</p>
              <p v-if="activeDocument.intakePending" role="status">正在预演入库范围…</p>
              <p v-if="activeDocument.intakeError" role="alert">{{ activeDocument.intakeError }}</p>
              <template v-if="activeDocument.intakeUnknown && documentWorkspace.saved(activeDocument)">
                <p>原模型请求的结果无法确认。重新预演可能再次消耗模型额度，不会直接入库。</p>
                <button type="button" :disabled="activeDocument.intakePending" @click="documentWorkspace.retryIntake(activeDocument)">重新预演</button>
              </template>
              <p v-if="activeDocument.intake && !activeDocument.intakePending">知识库 {{ activeDocument.intake.knowledge.documents }} 份 · {{ targetLabel(activeDocument.intake.business.target_type) }}：新增 {{ activeDocument.intake.business.summary.new }}，更新 {{ activeDocument.intake.business.summary.update }}，跳过 {{ activeDocument.intake.business.summary.skip }}<span v-if="activeDocument.intake.business.summary.error">，{{ activeDocument.intake.business.summary.error }} 行错误，入库需核对</span></p>
              <button v-if="!documentWorkspace.saved(activeDocument)" type="button" :disabled="!documentWorkspace.canSave(activeDocument)" @click="documentWorkspace.prepare(activeDocument)">预演入库范围</button>
              <button type="button" :disabled="!documentWorkspace.canSave(activeDocument)" @click="saveActiveDocument">{{ documentWorkspace.saved(activeDocument) ? '已保存' : '保存模板' }}</button>
            </template>
          </section>
        </div>
        <TemplateCandidatePreview v-if="activeDocument && activeDocumentProposal && expandedCandidateIndex !== null" :title="documentOriginalPreview ? `${activeDocument.displayName} · 原件（只读）` : activeDocumentProposal.candidates[expandedCandidateIndex].label" :explanation="documentOriginalPreview ? '' : activeDocumentProposal.candidates[expandedCandidateIndex].explanation" :layouts="documentOriginalPreview ? activeDocument.review?.layout || [] : activeDocumentProposal.result_previews?.[expandedCandidateIndex]?.layout || []" :initial-sheet="0" :selected="!documentOriginalPreview && activeDocument.candidateIndex === expandedCandidateIndex" :can-select="!activeDocument.phase && !activeDocument.unknown && !documentWorkspace.saved(activeDocument)" :read-only="documentOriginalPreview" :cell-style="cellStyle" @close="expandedCandidateIndex = null; documentOriginalPreview = false" @select="selectExpandedDocumentCandidate" />
      </template>
      <template v-if="!archiveOnSelect">
    <details v-if="!archiveOnSelect" class="elt-admin-panel"><summary>管理员与档案（配额、撤回）</summary>
      <p class="elt-quiet">原件长期保留；未显式配置时默认 10 GiB，配额不足时不能归档。打印版式未验证，不可发布企业模板库。</p>
      <button type="button" :disabled="busy" @click="loadArchiveQuota">查看配额</button>
      <p>{{ archiveQuotaInfo }}</p>
      <label>配额（MiB）：<input v-model.number="archiveQuotaMiB" type="number" min="1" max="1048576" step="1"></label>
      <button type="button" :disabled="busy" @click="saveArchiveQuota">设置配额</button>
      <button type="button" :disabled="busy" @click="loadArchiveAssets">查看原件档案</button>
      <div v-for="asset in archiveAssets" :key="asset.id">
        <p>{{ asset.name }} · {{ asset.state === 'active' ? '已归档' : '已撤回' }} · {{ asset.id }}</p>
        <p v-for="entry in asset.versions" :key="entry.id">版本 {{ entry.version }} · {{ entry.status }} · {{ entry.sha256 }}
          <button v-if="entry.status === 'pending'" type="button" :disabled="busy" @click="recoverArchive(entry.id)">核对完整性并恢复</button>
          <button v-if="entry.status === 'ready' && asset.state === 'active'" type="button" :disabled="busy" @click="downloadArchiveVersion(entry.id, asset.name)">下载原件版本</button>
          <button v-if="entry.status === 'ready' && asset.state === 'active'" type="button" :disabled="busy" @click="classifyArchiveVersion(entry.id, asset.name)">分类此版本</button>
          <button v-if="entry.status === 'ready' && asset.state === 'active' && entry.classification_id" type="button" :disabled="busy" @click="classifyArchiveVersion(entry.id, asset.name, entry.classification_id)">重新分类（保留历史）</button>
        </p>
        <div v-if="asset.state === 'active'" class="reviewed-template__version-picker">
          <input :ref="el => { versionFileInputs[asset.id] = el as HTMLInputElement | null }" class="reviewed-template__version-input" type="file" accept=".xlsx,.xls" :aria-label="`为 ${asset.name} 选择新版本`" tabindex="-1" :disabled="busy" @change="chooseArchiveVersion(asset.id, $event)">
          <button type="button" class="btn btn-sm btn-secondary" :aria-label="`为 ${asset.name} 选择新版本`" :disabled="busy" @click="versionFileInputs[asset.id]?.click()">选择文件</button>
          <span role="status" :title="versionUploads[asset.id]?.file.name">{{ versionUploads[asset.id]?.file.name || '未选择文件' }}</span>
        </div>
        <button v-if="asset.state === 'active'" type="button" :disabled="busy || !versionUploads[asset.id]" @click="appendArchiveVersion(asset)">保存新版本</button>
        <button v-if="asset.state === 'active'" type="button" :disabled="busy" @click="changeArchiveState(asset, 'trashed')">撤回</button>
        <button v-else type="button" :disabled="busy" @click="changeArchiveState(asset, 'active')">恢复</button>
      </div>
    </details>

      <div v-if="!archiveOnSelect">

    <div class="reviewed-template__step" data-elt-stage="classification">
    <h3 v-if="!archiveOnSelect">第二步：文件分类</h3>
    <h3 v-else class="elt-stage-title">处理结果 · 核对分类</h3>
    <p v-if="classificationNotice" role="status">{{ classificationNotice }}</p>
    <button type="button" :disabled="busy" @click="loadRecentClassifications">查看已保存分类</button>
    <details v-if="recentClassifications.length"><summary>已保存分类（归档来源可直接恢复；旧记录需选择相同原文件）</summary>
      <div v-for="item in recentClassifications" :key="item.sha256"><p>{{ item.name }} · {{ item.sha256 }} · {{ classificationStatus(item.latest) }}</p>
        <p v-if="item.template_write_state === 'locked'">模板保存正在进行或结果待核对；请勿重复保存，当前没有自动解锁入口。</p>
        <p v-for="warning in restrictions(item)" :key="warning" role="alert">{{ warning }}</p>
        <p v-for="sheet in item.latest?.sheets || []" :key="sheet.sheet">{{ sheet.sheet }}：{{ sheet.regions.map((region) => `${region.range} ${region.labels.map((label) => labelNames[label] || label).join('、')}`).join('；') }}</p>
        <button type="button" :disabled="busy || (!item.archive_version_id && files.length !== 1)" @click="restoreClassification(item)">恢复此分类并继续</button>
      </div>
    </details>
    <div v-if="classifications.length" class="classification-results">
      <template v-if="!archiveOnSelect">
      <p class="reviewed-template__platform-model" role="status">使用当前账号的模型配置<span v-if="platformModelId">：{{ platformModelProvider ? `${platformModelProvider}/` : '' }}{{ platformModelId }}</span>。</p>
      <button type="button" :disabled="busy" @click="analyzeClassifications()">模型分析已分类文件</button>
      <button v-if="busy && analysisProgress" type="button" @click="cancelAnalysis = true">停止后续分析</button>
      <p v-if="analysisProgress">{{ analysisProgress }}</p>
      </template>
      <details><summary>分类说明（可选）</summary>
        <p>下方坐标是物理片段；是否属于同一业务文档需另行核对。同类别不会自动合并，范围可能包含空白边缘，不表示已精确裁剪。</p>
      </details>
      <p v-for="group in classificationGroups" :key="group.key">{{ group.name }}：{{ group.files.join('；') }}</p>
      <label>批量设为 <select v-model="batchLabel"><option v-for="(label, key) in labelNames" :key="key" :value="key">{{ label }}</option></select></label>
      <button type="button" :disabled="!selectedRows.length || busy" @click="applyBatchLabel">应用到选中区域</button>
      <div v-for="(item, i) in classifications" :key="i">
        <label><input type="radio" name="template-file" :checked="file === files[i]" :disabled="busy || item.status !== 'classified'" @change="selectFile(i)"> {{ item.name }}</label>
        <small v-if="item.sha256">分类来源 SHA-256：{{ item.sha256 }}</small>
        <small v-if="item.conversion_receipt">有限用途派生副本（XLS/Word）；原件 SHA-256：{{ item.conversion_receipt.source_sha256 }}；转换器：{{ item.conversion_receipt.converter }}。未验证 Windows 像素级保真。</small>
        <p v-for="warning in restrictions(item)" :key="warning" role="alert">{{ warning }}</p>
        <p v-if="item.read_only_print_areas?.length">原打印区域：{{ item.read_only_print_areas.map((area) => `${area.sheet}: ${area.value}`).join('；') }}。逐文档提取时可能需要确认派生打印区域。</p>
        <small v-if="item.checkpoint">批次 {{ item.checkpoint.completed }}/{{ item.checkpoint.total }}；本轮 {{ item.checkpoint.calls_in_round ?? 0 }}/{{ item.checkpoint.max_calls }} 次：{{ item.checkpoint.message }}；停止只在批次之间生效。</small>
        <template v-if="!archiveOnSelect && item.checkpoint?.phase === 'failed' && item.classification_id">
          <p>服务端已记录失败响应；重试会再次调用模型，不会自动重发。</p>
          <button type="button" :disabled="busy" @click="analyzeClassifications(item, (item.checkpoint.calls_in_round ?? 0) >= item.checkpoint.max_calls)">重试模型分析</button>
        </template>
        <small v-if="item.template_write_state === 'locked'">模板保存正在进行或结果待核对；请勿重复保存，当前没有自动解锁入口。</small>
        <small v-if="item.status === 'classified'">{{ classificationStatus(item) }}</small>
        <template v-if="!item.sheets.some((sheet) => sheet.regions.some((region) => region.modified))">
          <p v-if="item.model_status === 'returned' && item.confirmed_document_count == null">逻辑文档总数待确认：跨批关系、未读或未分配内容可能尚未解决。</p>
          <p v-if="item.confirmed_document_count != null">已确认 {{ item.confirmed_document_count }} 个逻辑文档。</p>
          <p v-for="group in item.suggested_documents || []" :key="group.document_id">模型分组建议 {{ group.document_id }}：{{ group.fragments.map((part) => `${part.sheet}!${part.range}`).join('、') }}；仅供核对，未确认。</p>
        </template>
        <div v-if="item.fragment_links?.items.length && !item.sheets.some((sheet) => sheet.regions.some((region) => region.modified))">
          <p>可能的片段关联（仅供核对，尚未确认或合并）：</p>
          <p v-for="link in item.fragment_links.items" :key="`${link.sheet}:${link.first}:${link.second}`"><label><input v-model="link.selected" type="checkbox" :disabled="busy || link.status !== 'candidate'" @change="invalidateClassification(item)"> 同一文档</label> {{ link.sheet }}：{{ link.first }} ↔ {{ link.second }}；{{ link.model_group_suggested ? '模型建议同组；' : '' }}{{ link.repeated_header_observed ? '观察到重复表头；' : '' }}{{ link.shared_dependencies.length ? `模型共同引用 ${link.shared_dependencies.map((ref) => `${ref.sheet}!${ref.cell}`).join('、')}；` : '' }}{{ link.status === 'identity_conflict' ? '单据身份信息不一致，不能按续表合并，请核对。' : '关联仍待确认。' }}</p>
          <p v-if="item.fragment_links.omitted">还有 {{ item.fragment_links.omitted }} 条候选未展示。</p>
        </div>
        <p v-else-if="item.fragment_links?.items.length">区域已修改，之前的关联候选不再适用，请重新核对。</p>
        <label v-if="item.model_status === 'returned'"><input v-model="item.independent_confirmed" type="checkbox" :disabled="busy" @change="invalidateClassification(item)"> 我已核对未勾选关联的有内容片段各自是独立文档；仅完整覆盖且无未知内容时计算总数。</label>
        <p v-for="group in item.logical_documents || []" :key="group.logical_document_id">已确认同一文档：{{ group.fragments.map((part) => `${part.sheet}!${part.range}`).join('、') }}；取消勾选后重新确认可拆分。</p>
        <details v-if="item.input_summaries?.length"><summary>查看模型输入摘要及来源坐标（不含正文）</summary><pre>{{ JSON.stringify(item.input_summaries, null, 2) }}</pre></details>
        <details v-if="item.input_messages?.length"><summary>历史记录中的模型输入正文（旧记录未自动清理）</summary><pre>{{ JSON.stringify(item.input_messages, null, 2) }}</pre></details>
        <p v-if="item.model_status === 'returned'">模型仅分析下列已发送范围；未读或未分配部分仍待确认，不能视为全文件分类完成。<span v-if="item.budget"> 已调用 {{ item.budget.calls }} 次（每轮上限 {{ item.budget.max_calls }} 次）；尚有 {{ item.budget.unread }} 格未发送。</span></p>
        <p v-for="coverage in item.coverage || []" :key="coverage.sheet">{{ coverage.sheet }}：发送 {{ coverage.sent }}/{{ coverage.total }} 格；未发送 {{ coverage.unread.length }} 格，未归入区域 {{ coverage.unassigned.length }} 格，合并范围未发送 {{ coverage.merged_omitted }} 个，仍待确认。<span v-if="coverage.deferred_oversized_rows?.length"> {{ coverage.deferred_oversized_rows.length }} 格所在行超出安全预算，需人工处理。</span></p>
        <details v-for="coverage in item.coverage || []" :key="`coverage-${coverage.sheet}`"><summary>{{ coverage.sheet }} 未读、截断与未分配坐标</summary><p>未发送：{{ coverage.unread.join('，') || '无' }}</p><p>单元格值截断：{{ coverage.value_truncated.join('，') || '无' }}</p><p>超出单格预算、尚未发送：{{ coverage.deferred_large_values?.join('，') || '无' }}</p><p>当前未归入区域：{{ coverage.unassigned.join('，') || '无' }}</p><p v-if="coverage.model_unassigned">模型原始未分配：{{ coverage.model_unassigned.join('，') || '无' }}</p></details>
        <small v-if="item.status !== 'classified'">未支持：{{ item.message }}</small>
        <small v-if="analysisErrors[item.classification_id || item.name]">分析失败：{{ analysisErrors[item.classification_id || item.name] }}。</small>
        <button v-if="item.classification_id && item.version && item.model_status === 'returned'" type="button" :disabled="busy" @click="reloadAutoSlices(item)">重新加载切片（不调用模型）</button>
        <div v-if="item.classification_id && autoSlices[item.classification_id]?.version === item.version">
          <p>自动裁切结果：未确认的区域关系请核对，下载文件保留原始数据。</p>
          <p v-for="slice in autoSlices[item.classification_id].slices" :key="slice.index">
            {{ slice.fragments.map((part) => `${part.sheet}!${part.range}`).join('、') }}
            {{ slice.basis === 'ungrouped_region' ? '（模型未确定单据归组）' : '（模型建议同一单据）' }}
            {{ slice.filename }}
            <button type="button" :disabled="busy" @click="downloadAutoSlice(item, slice)">下载裁切 Excel</button>
            <button type="button" :disabled="busy || candidateSliceBlocked(item, slice)" @click="previewAutoSlice(i, slice)">用此单据生成模板</button>
          </p>
        </div>
        <div v-for="(sheet, j) in item.sheets" :key="j">
          <strong>{{ sheet.sheet }}（已读取 {{ sheet.checked_cells }} 个非空格）</strong>
          <p v-if="!processableSheet(sheet)">{{ sheet.processing_message || '隐藏工作表不能作为独立模板提取；原件保持不变。' }}</p>
          <div v-for="(region, k) in sheet.regions" :key="k" class="classification-region">
            <label><input type="radio" name="template-region" :checked="file === files[i] && selectedRegion === `${sheet.sheet} / ${region.range}`" :disabled="busy || !processableSheet(sheet)" @change="selectRegion(i, j, k)"> 选择此区域定位</label>
            <label><input v-model="selectedRows" type="checkbox" :value="`${i}:${j}:${k}`" :disabled="busy"> {{ region.range }} {{ region.parent_heading }}（边界待确认）</label>
            <small v-if="region.modified || region.label_source === 'user' || region.range_source === 'user'">用户修正</small>
            <label v-for="(label, key) in labelNames" :key="key"><input type="checkbox" :checked="region.labels.includes(key)" :disabled="busy" @change="toggleLabel(region, key, ($event.target as HTMLInputElement).checked)"> {{ label }}</label>
            <small v-if="region.evidence.length">依据：{{ region.evidence.map((e) => `${e.cell}「${e.matched}」`).join('，') }}</small>
            <small v-else>{{ region.modified ? '预筛无匹配依据，当前标签由用户修改。' : '没有匹配依据，待确认；仍可预览模板。' }}</small>
            <small v-if="region.suggested_labels?.length">模型原建议 {{ region.suggested_labels.map((label) => labelNames[label] || label).join("、") }}；</small>
            <small v-if="region.context_warning">{{ region.context_warning }}</small>
            <small v-if="region.continuation_context">参考 {{ region.continuation_context.parent_range }} 第 {{ region.continuation_context.parent_header_row }} 行与本区域第 {{ region.continuation_context.header_row }} 行的重复表头。</small>
            <small v-if="region.value_extent && !region.modified">非空格范围 {{ region.value_extent }}（仅供参考，样式、合并及说明可能在其外；未裁剪原范围）。</small>
            <small v-if="region.anomaly_reason">排除：{{ region.anomaly_reason }}</small>
            <small v-if="region.reason">模型解释：{{ region.reason }}（仅供核对）</small>
            <small>{{ region.dependency_status }}</small>
            <details><summary>查看表头、合并与可能的共享说明</summary>
              <label>调整区域坐标 <input :value="region.range" :disabled="busy" @input="changeRegionRange(region, sheet, ($event.target as HTMLInputElement).value)"></label>
              <small>修改后由服务端重新检查边界、重叠和合并单元格。</small>
              <p>表头：{{ region.header_cells.map((h) => `${h.cell}「${h.value}」`).join('，') || '未识别' }}</p>
              <p>合并范围：{{ region.merged_ranges.join('，') || '无' }}</p>
              <p>可能的图例或说明：{{ region.possible_shared_context.map((c) => c.cell).join('，') || '未识别' }}；关联需人工确认。</p>
              <p v-if="region.dependencies?.length">模型建议依赖：{{ region.dependencies.map((c) => `${c.sheet}!${c.cell}`).join('，') }}；需人工确认。</p>
              <template v-if="archiveOnSelect">
                <label>拆分当前片段（每行一个完整区域）<textarea v-model="region.splitDraft" :disabled="busy" rows="3" placeholder="A1:F12&#10;A13:F26"></textarea></label>
                <small>新片段须完整覆盖当前范围，不得重叠、越界或切断合并单元格。提交校验后需要重新确认续表关系，原件不变。</small>
                <button type="button" :disabled="busy || !region.splitDraft?.trim()" @click="splitRegion(item, sheet, region)">拆分此片段</button>
              </template>
            </details>
          </div>
        </div>
      </div>
      <button type="button" :disabled="!file || busy" @click="confirmClassifications">确认分类并继续</button>
      <small>预览前需确认分类；未知会保留为未知，用户可确认继续。</small>
    </div>
    </div>

      </div>
      <div class="elt-template-picker" aria-label="候选模板与处理选项" :aria-busy="busy" v-show="!archiveOnSelect || !!file || !!savedId">

    <div class="reviewed-template__step" data-elt-stage="template">
    <h3 v-if="!archiveOnSelect">第三步：清理 Excel 并保存到模板库</h3>
    <p v-for="group in classifications[files.indexOf(file as File)]?.logical_documents || []" :key="group.logical_document_id">已确认的文档片段：{{ group.fragments.map((part) => `${part.sheet}!${part.range}`).join('、') }}。</p>
    <details v-if="!archiveOnSelect"><summary>清理与保留说明</summary>
      <p>从所选文档片段生成副本并提供清理建议；无法保真的跨区依赖会阻断生成。公式和不确定内容默认保留。默认不调用模型；使用模型前须明确授权文件内容发送范围。</p>
      <p>归档原件长期保留；模板生成过程中的临时副本按既有规则在 7 天后清理，已保存模板按模板库规则保留。旧记录及旧副本不会自动迁移。记录中的预览或模型输出仍可能包含表格内容。</p>
    </details>
    <p v-if="file && !archiveOnSelect">当前文件：{{ file.name }}</p>
    <details v-if="archiveOnSelect && classifications.some(item => item.status === 'classified')"><summary>切换处理文件或片段</summary>
      <div v-for="(item, i) in classifications" :key="i">
        <template v-if="item.status === 'classified'">
          <button type="button" :disabled="busy || file === files[i]" @click="selectFile(i)">{{ item.name }}</button>
          <template v-for="(sheet, j) in item.sheets" :key="sheet.sheet">
            <button v-for="(region, k) in sheet.regions" :key="region.range" type="button" :disabled="busy || !processableSheet(sheet)" @click="selectRegion(i, j, k)">{{ sheet.sheet }} / {{ region.range }}</button>
            <small v-if="!processableSheet(sheet)">{{ sheet.processing_message || '隐藏工作表不能作为独立模板提取；原件保持不变。' }}</small>
          </template>
        </template>
      </div>
    </details>
    <p v-if="selectedRegion && !archiveOnSelect">所选区域：{{ selectedRegion }}。若该区域属于已确认的多片段文档，将一起提取。</p>
    <details v-if="!archiveOnSelect"><summary>处理选项</summary>
    <p>使用当前账号的模型配置生成候选。</p>
    <label v-if="selectedRegion"><input v-model="selectedPrintArea" type="checkbox" :disabled="busy"> 同意在派生文件中将打印范围设为所选片段，可能超出原打印范围并包含原未打印的签字栏；原件不变，页眉页脚保留。</label>
    <label>模板名称 <input v-model="name" :disabled="busy"></label>
    </details>
    <button v-if="!archiveOnSelect || !review" type="button" :disabled="!file || !classificationConfirmed || !previewSelectionReady || busy || (archiveOnSelect && modelFlow)" @click="preview()">预览清理候选</button>
    <button v-if="archiveOnSelect && error.includes('请明确选择所选片段作为派生打印区域')" type="button" :disabled="!file || !classificationConfirmed || !previewSelectionReady || busy" @click="retrySelectedPrintArea">按所选片段生成副本并重试（原件不变）</button>
    <button v-if="archiveOnSelect && !documentWorkspace.documents.value.length" ref="candidateCapsule" type="button" class="reviewed-template__candidate-capsule" :class="{ 'reviewed-template__candidate-capsule--selected': !!chosenCandidate }" aria-haspopup="dialog" :aria-expanded="templatePickerOpen" :aria-controls="candidatePickerId" :disabled="busy || !proposal?.candidates.length" @click="openCandidatePicker">{{ chosenCandidate?.label || (busy ? '模板处理中…' : proposal?.candidates.length ? '选择模板' : '暂无可选模板') }} <span aria-hidden="true">⌄</span></button>
    <div v-if="!archiveOnSelect && workbookReports.length" class="workbook-thread workbook-thread--live" aria-label="工作情况回报">
      <span class="workbook-thread__spine" aria-hidden="true"></span>
      <WorkbookEmployeeReport v-for="report in workbookReports" :key="report.employee" v-bind="report" />
    </div>
    <div v-if="review">
      <p v-if="review.selected_region?.print_area_mode === 'selected'">已按您的选择设置派生打印范围：原范围 {{ review.selected_region.source_print_areas?.map((area) => area.value).join('；') || '未设置' }} → 派生范围 {{ review.selected_region.derived_print_area || '未设置' }}；原件不变。</p>
      <div v-if="!archiveOnSelect || templatePickerOpen" class="reviewed-template__candidate-popover" :class="{ 'elt-template-picker__layer': archiveOnSelect }" @click.self="closeCandidatePicker" @wheel.self.prevent @touchmove.self.prevent>
      <section ref="candidatePickerPanel" class="elt-template-picker__panel" :id="candidatePickerId" :role="archiveOnSelect ? 'dialog' : undefined" :aria-modal="archiveOnSelect ? true : undefined" :aria-label="archiveOnSelect ? '可选模板' : undefined" tabindex="-1">
      <header v-if="archiveOnSelect" class="elt-template-picker__bar"><h3>可选模板</h3><button type="button" data-dialog-initial-focus aria-label="关闭可选模板" @click="closeCandidatePicker">关闭</button></header>
      <details><summary>预览说明</summary>
        <p>基于实际生成的候选工作簿属性的布局近似预览，不是 Excel 像素截图；公式显示表达式，未计算结果。保存时原公式缓存值会清除，需在支持计算的表格软件中打开重算。仅展示每表前 40 行、20 列和前 20 张表；超出范围请下载核对。</p>
      </details>
      <details class="reviewed-template__source-ref"><summary>查看原件派生副本</summary>
        <label v-if="review.layout?.length">工作表 <select v-model.number="sheetIndex"><option v-for="(sheet, i) in review.layout" :key="sheet.sheet" :value="i">{{ sheet.sheet }}{{ sheet.truncated ? '（预览截断）' : '' }}</option></select></label>
        <div class="reviewed-template__preview reviewed-template__preview--source">
          <template v-if="layoutFor(0)"><table><colgroup><col v-for="(width, col) in layoutFor(0)!.widths" :key="col" :style="{ width: `${width * 7}px` }"></colgroup><tbody>
            <tr v-for="(row, rowIndex) in layoutFor(0)!.rows" :key="rowIndex" :style="{ height: `${row.height * 1.333}px` }">
              <td v-for="cell in row.cells" :key="cell.cell" :rowspan="cell.rowspan" :colspan="cell.colspan" :style="cellStyle(cell)">{{ cell.value }}</td>
            </tr></tbody></table></template>
          <small v-else>此版本无成品布局预览，请重新生成后核对。</small>
        </div>
      </details>
      <div class="reviewed-template__previews reviewed-template__previews--a4" role="list" aria-label="候选模板">
        <div
          v-for="(candidate, index) in proposal.candidates"
          :key="candidate.id"
          class="reviewed-template__preview reviewed-template__preview--a4 reviewed-template__preview--capsule"
          :class="{
            'reviewed-template__preview--selected': candidateIndex === index,
          }"
          role="listitem"
          @click="openCandidatePreview(index)"
        >
          <button type="button" class="reviewed-template__a4-open" aria-haspopup="dialog" :aria-label="`放大预览模板 ${index + 1}：${candidate.label}`" @click.stop="openCandidatePreview(index)"><span class="reviewed-template__a4-label">模板 {{ index + 1 }}：{{ candidate.label }}</span><small>放大预览</small></button>
          <span class="reviewed-template__a4-page">
            <template v-if="layoutFor(index + 1)"><table><colgroup><col v-for="(width, col) in layoutFor(index + 1)!.widths" :key="col" :style="{ width: `${width * 7}px` }"></colgroup><tbody>
              <tr v-for="(row, rowIndex) in layoutFor(index + 1)!.rows" :key="rowIndex" :style="{ height: `${row.height * 1.333}px` }">
                <td v-for="cell in row.cells" :key="cell.cell" :rowspan="cell.rowspan" :colspan="cell.colspan" :style="cellStyle(cell)">{{ cell.value }}</td>
              </tr></tbody></table></template>
            <small v-else>此版本无成品布局预览，请重新生成后核对。</small>
          </span>
          <small v-if="equivalentTo(index)" class="reviewed-template__a4-meta">与模板 {{ equivalentTo(index) }} 清理结果相同</small>
          <small v-else class="reviewed-template__a4-meta">{{ candidate.explanation }}</small>
          <span class="reviewed-template__a4-actions" @click.stop @keydown.stop>
            <button type="button" class="reviewed-template__select-candidate" :aria-pressed="candidateIndex === index" :disabled="busy" @click="pickCandidate(index)">{{ candidateIndex === index ? '已选择' : '选择此模板' }}</button>
            <button v-if="proposal.result_previews?.[index]" type="button" :disabled="busy" @click="downloadCandidate(index)">下载候选核对</button>
            <details><summary>查看差异与理由</summary><p>{{ candidate.explanation }}</p><p>清除 {{ candidate.clear.length }} 格；不确定内容保留。{{ candidate.clear.length ? '' : '与原件相同，待确认。' }}</p></details>
          </span>
        </div>
      </div>
      <p class="reviewed-template__a4-hint">点击卡片边框或预览区放大核对；点击「选择此模板」选用，核对后再保存入库。</p>
      <p v-if="!archiveOnSelect">版本 {{ selectedVersion + 1 }} · {{ proposal.model.status === 'returned' ? '模型已返回建议，尚待用户确认' : '模型未返回，请查看处理诊断' }}<span v-if="proposal.model.status === 'returned'"> · 输入 {{ proposal.model.cells_sent }}/{{ proposal.model.cells_total }} 格{{ proposal.model.truncated ? '（已截断）' : '' }}</span></p>
      <details v-if="archiveOnSelect" class="reviewed-template__diagnostics"><summary>处理诊断</summary>
        <p>{{ processingDiagnostic }}</p>
      </details>
      <details v-if="proposal.model.input_summary"><summary>查看模型输入摘要及来源坐标（不含正文）</summary><pre>{{ JSON.stringify(proposal.model.input_summary, null, 2) }}</pre></details>
      <details v-if="proposal.model.input_messages"><summary>历史记录中的模型输入正文（旧记录未自动清理）</summary><pre>{{ JSON.stringify(proposal.model.input_messages, null, 2) }}</pre></details>
      <button v-for="(_, index) in proposals" :key="index" type="button" :disabled="busy || selectedVersion === index" @click="switchVersion(index)">查看版本 {{ index + 1 }}</button>
      <template v-if="!archiveOnSelect">
      <label>自然语言修改建议 <input v-model="feedback" :disabled="busy" placeholder="例如：保留客户信息，清理产品明细"></label>
      <button type="button" :disabled="busy || selectedVersion !== proposals.length - 1 || !feedback.trim()" @click="refine">生成新一轮三个模板</button>
      <p>服务端保留 {{ proposals.length }} 个提案版本；历史版本仅供查看，保存和修改需使用最新版本。</p>
      </template>
      </section>
      </div>
      <TemplateCandidatePreview v-if="expandedCandidateIndex !== null && proposal.candidates[expandedCandidateIndex]" :title="`模板 ${expandedCandidateIndex + 1}：${proposal.candidates[expandedCandidateIndex].label}`" :explanation="proposal.candidates[expandedCandidateIndex].explanation" :layouts="proposal.result_previews?.[expandedCandidateIndex]?.layout || []" :initial-sheet="sheetIndex" :selected="candidateIndex === expandedCandidateIndex" :can-select="!busy" :cell-style="cellStyle" @close="expandedCandidateIndex = null" @select="selectExpandedCandidate" />
      <template v-if="!archiveOnSelect || chosenCandidate">
      <p v-for="warning in currentRestrictions" :key="warning" role="alert">{{ warning }}</p>
      <section class="reviewed-template__intake-plan" aria-label="本次入库范围">
        <p v-if="intakePending" role="status">正在预演入库目标和记录数量，尚未写入模板、知识库或业务数据…</p>
        <p v-if="intakeError" role="alert">{{ intakeError }}</p>
        <template v-if="intakePlan && !intakePending && !intakeError">
          <p>知识库：{{ actionLabel(intakePlan.knowledge.action) }} {{ intakePlan.knowledge.documents }} 份文档。</p>
          <p v-if="intakePlan.business.target_type === 'knowledge'">业务数据：仅知识资料，无业务记录写入。</p>
          <p v-else>业务目标：{{ targetLabel(intakePlan.business.target_type) }}；预计新增 {{ intakePlan.business.summary.new }} 行、更新 {{ intakePlan.business.summary.update }} 行、跳过 {{ intakePlan.business.summary.skip }} 行、错误 {{ intakePlan.business.summary.error }} 行。</p>
          <p v-if="intakeZeroRowWarning" role="alert">预演可写入行为 0：确认入库也不会写入业务行（无报错≠已入库）。请核对原件与候选后再保存。</p>
          <p v-if="intakePlan.business.summary.error">错误行不写入业务库，仍留在知识库文档中。正确行按预演写入。</p>
          <p>确认后保存到当前企业模板库。同一块版式留在一份模板里；版式相同则沿用已有模板，不另存一份。并按上方同一预演写入；重复数据跳过，更新范围以预演为准。撤回仅回退本批知识和业务写入，原件和模板保留。</p>
        </template>
        <button type="button" :disabled="busy || intakePending || !canCommitSelectedTemplate()" @click="prepareIntake">重新预演入库范围</button>
      </section>
      <template v-if="archiveOnSelect">
        <p class="reviewed-template__intake-note">本次处理 1 份所选文档（{{ file?.name }}{{ selectedRegion ? ` / ${selectedRegion}` : '' }}）。同一块版式留在一份模板里；版式相同则沿用已有模板。点击下方按钮会把清理后的模板保存到当前企业模板库（同一业务空间内按模板权限可见），并用原件写入知识库及自动识别的业务域；目标和数量以上方预演为准。请先下载候选核对。撤回仅回退本批知识与业务写入，保留原件和模板。</p>
        <button type="button" :disabled="!canConfirmIntake" @click="save">使用此模板并入库</button>
      </template>
      <template v-else>
        <label><input v-model="publishToTenant" type="checkbox" :disabled="busy || publicationRestricted"> 确认发布清理后的文件到企业共享模板库，并启动知识库及业务域入库（本次 1 份所选文档，目标及数量见上方预演）；请检查是否仍有不应共享的信息。原件和审阅记录仍为私有。</label>
        <button type="button" :disabled="publicationRestricted || !publishToTenant || !canConfirmIntake" @click="save">保存所选模板</button>
      </template>
      </template>
    </div>
    <p v-if="savedId">{{ savedReused ? '模板库里已有相同版式，沿用那一份。' : '已保存到模板库。' }}{{ savedModelStatus }}<button type="button" :disabled="busy" @click="download(savedId)">下载清理后的模板</button></p>
    <div v-if="ingestBatchId" class="elt-ingest-progress" aria-label="自动入库真实进度">
      <div class="elt-ingest-progress__row">
        <span>知识库</span>
        <div class="elt-ingest-progress__track" role="progressbar" :aria-valuenow="Number(kbProgress?.pct || 0)" aria-valuemin="0" aria-valuemax="100">
          <div class="elt-ingest-progress__fill elt-ingest-progress__fill--kb" :style="{ width: `${Number(kbProgress?.pct || 0)}%` }" />
        </div>
        <small>{{ Number(kbProgress?.pct || 0) }}% · {{ kbProgress?.document_written && !kbProgress.index_status ? '历史向量回执未核验' : (kbProgress?.message || kbProgress?.stage || '…') }}<template v-if="kbProgress && ('document_written' in kbProgress || 'embedding_count' in kbProgress)"> · 文档{{ kbProgress.document_written ? '已写入' : '未写入' }} / 文档分块向量 {{ kbProgress.index_status && typeof kbProgress.embedding_count === 'number' ? kbProgress.embedding_count : '待核对' }}（{{ kbProgress.rag_enabled == null ? '语义检索待核对' : (kbProgress.rag_enabled ? '语义检索开' : '语义检索关') }}）</template></small>
      </div>
      <div class="elt-ingest-progress__row">
        <span>业务域</span>
        <div class="elt-ingest-progress__track" role="progressbar" :aria-valuenow="Number(businessProgress?.pct || 0)" aria-valuemin="0" aria-valuemax="100">
          <div class="elt-ingest-progress__fill elt-ingest-progress__fill--biz" :style="{ width: `${Number(businessProgress?.pct || 0)}%` }" />
        </div>
        <small>{{ Number(businessProgress?.pct || 0) }}% · {{ businessProgress?.message || businessProgress?.stage || '…' }}</small>
      </div>
    </div>
    </div>

      </div>
      </template>
    </div>
    <section v-if="archiveOnSelect && !files.length" aria-label="恢复已保存分类">
      <button type="button" :disabled="busy" @click="loadRecentClassifications">查看已保存分类</button>
      <div v-for="item in recentClassifications.filter(entry => entry.archive_version_id && entry.latest)" :key="item.classification_id">
        <span>{{ item.name }} · 编号 {{ item.classification_id.slice(0, 8) }} · {{ item.checkpoint ? `已完成 ${item.checkpoint.completed}/${item.checkpoint.total} 批` : classificationStatus(item.latest) }}</span>
        <button type="button" :disabled="busy" @click="restoreClassification(item)">恢复此分类并继续</button>
      </div>
    </section>
    <button v-if="archiveOnSelect && currentClassification?.checkpoint?.phase === 'failed'" type="button"
      :disabled="busy || archiveRunPending" @click="recoverSavedAnswer">核验已保存回答</button>
    <div
      class="elt-composer"
      :class="{ 'elt-composer--dragover': composerDragOver }"
      @dragenter.prevent="onComposerDragEnter"
      @dragover.prevent="onComposerDragOver"
      @dragleave.prevent="onComposerDragLeave"
      @drop.prevent="onComposerDrop"
    >
      <div v-if="composerDragOver" class="elt-composer__drop" role="status">松开以加入文件或文件夹</div>
      <input
        ref="fileInputRef"
        class="elt-composer__file-input"
        type="file"
        accept=".xlsx,.xls,.docx"
        multiple
        :disabled="busy || documentWorkPending"
        @change="choose"
      >
      <div class="elt-composer__sources">
        <button type="button" class="elt-composer__attach" :disabled="busy || documentWorkPending" @click="openFilePicker">添加文件</button>
        <button type="button" class="elt-composer__folder" :disabled="busy || documentWorkPending" @click="openFolderPicker">添加文件夹</button>
      </div>
      <div class="elt-composer__chips" aria-label="待处理文件">
        <span v-for="(item, index) in files" :key="index" class="elt-composer__chip">{{ item.webkitRelativePath || item.name }}</span>
        <span v-if="!files.length" class="elt-composer__placeholder">可一次多选，或拖入文件、文件夹（.xlsx / .xls / .docx）</span>
      </div>
      <label class="elt-composer__prompt">
        <span class="sr-only">整理要求</span>
        <textarea
          v-model="composerDraft"
          class="elt-composer__input"
          rows="2"
          :disabled="busy"
          placeholder="输入整理要求，例如：保留客户栏，清理明细空白行"
          @keydown.enter.exact.prevent="submitComposerRequirement"
        ></textarea>
      </label>
      <button
        type="button"
        class="elt-composer__send"
        :disabled="busy || !composerDraft.trim()"
        @click="submitComposerRequirement"
      >发送</button>
      <button
        type="button"
        class="elt-composer__start"
        :disabled="!files.length || files.length > 200 || busy || documentWorkPending || archiveRunPending"
        :data-round-approval="newRoundKey"
        :aria-label="newRoundTarget ? `${startProcessingLabel}（${newRoundTarget.name}）` : startProcessingLabel"
        :title="newRoundTarget?.name"
        @click="startProcessing(newRoundKey)"
      >{{ startProcessingLabel }}</button>
      <button
        v-if="archiveOnSelect ? archiveRunPending : classifications.some((item) => item.status !== 'classified')"
        type="button"
        class="elt-composer__retry"
        :disabled="archiveOnSelect ? cancelAnalysis : !files.length || files.length > 200 || busy"
        @click="archiveOnSelect ? stopArchiveProcessing() : classify()"
      >{{ archiveOnSelect ? cancelAnalysis ? '正在停止…' : '停止后续处理' : '重试未完成文件' }}</button>
      <p class="elt-composer__hint">可一次多选文件或整个文件夹 · 再次添加会留在本批 · 每批最多 200 个 · 单文件 &lt; 50 MB · 整批 &lt; 50 MB</p>
    </div>
  </section>

</template>


<style scoped>
.reviewed-template {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1rem;
  border: 1px solid var(--xc-color-border);
  border-radius: 12px;
  margin: 1rem 0;
  background: var(--xc-color-surface);
  min-width: 0;
}
.reviewed-template :where(button, select, input:not([type]), input[type="text"], input[type="number"]) {
  font: inherit; color: var(--xc-color-text); background: var(--xc-color-surface); border: 1px solid var(--xc-color-border-strong); border-radius: var(--xc-radius-md); padding: 0.45rem 0.7rem; max-width: 100%;
}
.reviewed-template button { cursor: pointer; transition: border-color var(--xc-transition-fast); }
.reviewed-template :where(button):hover:not(:disabled) { border-color: var(--xc-color-primary); color: var(--xc-color-primary); }
.reviewed-template button:disabled { opacity: 0.55; cursor: not-allowed; }
.reviewed-template button:focus-visible, .reviewed-template select:focus-visible, .reviewed-template input:focus-visible, .elt-composer__input:focus-visible { outline: 2px solid var(--xc-color-primary); outline-offset: 2px; }
.reviewed-template input[type="checkbox"], .reviewed-template input[type="radio"] { accent-color: var(--xc-color-primary); }
.reviewed-template summary { cursor: pointer; color: var(--xc-color-text-secondary); }
.reviewed-template pre { overflow: auto; max-width: 100%; }
.reviewed-template--chatlike {
  flex: 1 1 auto;
  min-height: 0;
  margin: 0;
  padding: 0;
  border: none;
  border-radius: 0;
  background: transparent;
  gap: 0;
}
.elt-intake-feed {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 0.5rem 0.25rem 1rem;
}
.elt-intake-empty {
  margin: auto;
  max-width: 28rem;
  text-align: center;
  color: var(--xc-color-text-secondary);
  padding: 2rem 1rem;
}
.elt-intake-empty__title {
  margin: 0 0 0.5rem;
  font-size: 1.15rem;
  color: var(--xc-color-text);
  font-weight: 600;
}
.elt-quiet { color: var(--xc-color-muted); font-size: 13px; }
.elt-bubble {
  align-self: flex-start;
  max-width: min(40rem, 100%);
  padding: 0.7rem 0.9rem;
  border-radius: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.elt-bubble--user { align-self: flex-end; background: var(--xc-color-primary); color: var(--xc-color-surface); }
.elt-bubble--system { background: var(--xc-color-surface-2); color: var(--xc-color-text); }
.elt-bubble--error { background: var(--xc-color-danger-bg); color: var(--xc-color-danger); }
.elt-intake-report__summary { margin: 0; }
.elt-intake-report__details { margin-top: var(--xc-space-2); }
.elt-intake-report__details summary { cursor: pointer; color: var(--xc-color-text-secondary); }
.elt-intake-report__details ul { margin: var(--xc-space-2) 0 0; padding-left: 1.2rem; max-height: 12rem; overflow: auto; }
.elt-intake-report__details li { font-size: 0.875em; color: var(--xc-color-text-secondary); }
.elt-processing-feedback { display: flex; align-items: center; gap: var(--xc-space-3); min-height: 2.5rem; }
.elt-processing-feedback--busy { border: 1px solid var(--xc-color-primary); color: var(--xc-color-text); background: color-mix(in srgb, var(--xc-color-primary) 8%, var(--xc-color-surface)); }
.elt-processing-feedback__spinner { width: 1.1rem; height: 1.1rem; flex: 0 0 auto; border: 2px solid var(--xc-color-border); border-top-color: var(--xc-color-primary); border-radius: 50%; animation: elt-progress-spin 0.9s linear infinite; }
@keyframes elt-progress-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .elt-processing-feedback__spinner { animation: none; } }
.elt-stage-title { margin: 0 0 0.35rem; font-size: 1rem; color: var(--xc-color-text); }
.elt-admin-panel {
  margin: 0.25rem 0;
  padding: 0.5rem 0.75rem;
  border: 1px dashed var(--xc-color-border);
  border-radius: 8px;
  background: var(--xc-color-surface);
  color: var(--xc-color-text-secondary);
  font-size: 13px;
}
.elt-template-picker { min-width: 0; }
.reviewed-template .reviewed-template__candidate-capsule { display: inline-flex; align-items: center; justify-content: space-between; gap: var(--xc-space-3); width: fit-content; max-width: 100%; border-radius: var(--xc-radius-full); border-color: var(--xc-color-warning); background: color-mix(in srgb, var(--xc-color-warning) 8%, var(--xc-color-surface)); }
.reviewed-template .reviewed-template__candidate-capsule--selected { border-color: var(--xc-color-success); background: color-mix(in srgb, var(--xc-color-success) 8%, var(--xc-color-surface)); }
.reviewed-template .reviewed-template__candidate-capsule--saved { border-color: var(--xc-color-success); background: color-mix(in srgb, var(--xc-color-success) 8%, var(--xc-color-surface)); }
.reviewed-documents { display: flex; flex-wrap: wrap; gap: var(--xc-space-2); }
.workbook-thread { display: flex; flex-direction: column; align-items: flex-start; gap: var(--xc-space-2); background: transparent; border: 0; }
.workbook-thread--live { position: relative; gap: var(--xc-space-6); padding: var(--xc-space-2) 0; }
.workbook-thread__spine { position: absolute; top: 1.15rem; bottom: 1.15rem; left: 7px; width: 1px; background: color-mix(in srgb, var(--xc-color-primary) 32%, transparent); pointer-events: none; }
.workbook-thread--live .workbook-node { display: grid; grid-template-columns: 16px minmax(0, 1fr); column-gap: var(--xc-space-3); align-items: start; width: min(40rem, 100%); background: transparent; border: 0; box-shadow: none; }
.workbook-node__who { margin: 0; color: var(--xc-color-text); font-size: 13px; font-weight: 600; line-height: 1.4; }
.workbook-thread--live :deep(.workbook-node__dot),
.workbook-thread--live .workbook-node__dot { width: 7px; height: 7px; margin-top: 0.4rem; justify-self: center; border-radius: 50%; background: var(--xc-color-primary); box-shadow: 0 0 0 3px color-mix(in srgb, var(--xc-color-primary) 16%, transparent); }
.workbook-thread--live :deep(.workbook-node__dot--quiet) { background: var(--xc-color-muted); box-shadow: 0 0 0 3px color-mix(in srgb, var(--xc-color-muted) 24%, transparent); }
.reviewed-template__candidate-capsule small { color: var(--xc-color-muted); }
.reviewed-document-picker__options { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--xc-space-3); }
.reviewed-document-picker .elt-template-picker__bar { position: sticky; top: 0; z-index: 1; background: var(--xc-color-surface); padding-bottom: var(--xc-space-2); }
@media (max-width: 1100px) { .reviewed-document-picker__options { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 600px) { .reviewed-document-picker__options { grid-template-columns: 1fr; } }
.elt-template-picker__layer { position: fixed; inset: 0; z-index: 10040; display: grid; place-items: center; padding: var(--xc-space-4); background: color-mix(in srgb, var(--xc-color-text) 45%, transparent); }
.elt-template-picker__panel { min-width: 0; }
.elt-template-picker__layer .elt-template-picker__panel { width: min(72rem, 100%); max-height: 88dvh; overflow: auto; overscroll-behavior: contain; box-sizing: border-box; padding: var(--xc-space-4); border: 1px solid var(--xc-color-border); border-radius: var(--xc-radius-lg); background: var(--xc-color-surface); box-shadow: var(--xc-shadow-lg); }
.elt-template-picker__bar { display: flex; align-items: center; justify-content: space-between; gap: var(--xc-space-3); margin-bottom: var(--xc-space-3); }
.elt-template-picker__bar h3 { margin: 0; color: var(--xc-color-text); }
.elt-template-picker__layer .reviewed-template__a4-page { aspect-ratio: 210 / 297; height: auto; width: 100%; overflow: hidden; position: relative; box-sizing: border-box; }
.elt-template-picker__layer .reviewed-template__a4-scale { transform-origin: top left; will-change: transform; }
.elt-template-picker__layer .reviewed-template__a4-page table { width: max-content; max-width: none; }
.elt-template-picker__layer .reviewed-template__a4-meta { display: none; }
.elt-template-picker__layer .reviewed-template__a4-actions { gap: var(--xc-space-2); }
.elt-template-picker__layer .reviewed-template__a4-actions details { width: 100%; box-sizing: border-box; }
.elt-composer {
  position: sticky;
  bottom: 0;
  display: grid;
  grid-template-columns: auto 1fr auto;
  grid-template-areas:
    "sources chips start"
    "prompt prompt send"
    "hint hint hint";
  gap: 0.5rem 0.65rem;
  align-items: center;
  padding: 0.75rem 0.85rem;
  border: 1px solid var(--xc-color-border);
  border-radius: 16px;
  background: var(--xc-color-surface);
  box-shadow: var(--xc-shadow-sm);
  margin-top: auto;
}
.elt-composer--dragover { border-color: var(--xc-color-primary); background: color-mix(in srgb, var(--xc-color-primary) 8%, var(--xc-color-surface)); }
.elt-composer__drop {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  border-radius: 16px;
  background: color-mix(in srgb, var(--xc-color-primary) 88%, transparent);
  color: var(--xc-color-surface);
  font-weight: 600;
  z-index: 2;
}
.elt-composer__file-input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
.elt-composer__sources { grid-area: sources; display: flex; flex-wrap: wrap; gap: 0.35rem; }
.elt-composer__chips {
  grid-area: chips;
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  min-width: 0;
  max-height: 4.5rem;
  overflow: auto;
}
.elt-composer__chip {
  padding: 0.25rem 0.55rem;
  border-radius: 999px;
  background: var(--xc-color-surface-2);
  color: var(--xc-color-text);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.elt-composer__placeholder { color: var(--xc-color-muted); font-size: 13px; }
.elt-composer__prompt { grid-area: prompt; min-width: 0; }
.elt-composer__input {
  color: var(--xc-color-text);
  box-sizing: border-box;
  width: 100%;
  min-height: 2.6rem;
  resize: vertical;
  border: 1px solid var(--xc-color-border-strong);
  border-radius: 10px;
  padding: 0.45rem 0.65rem;
  font: inherit;
  line-height: 1.4;
  background: var(--xc-color-surface);
}
.elt-composer__send {
  grid-area: send;
  justify-self: end;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
.elt-composer__start,
.elt-composer__retry,
.elt-composer__attach,
.elt-composer__folder,
.elt-composer__send {
  border-radius: 10px;
  padding: 0.55rem 0.9rem;
  border: 1px solid var(--xc-color-border);
  background: var(--xc-color-surface);
  color: var(--xc-color-text-secondary);
}
.elt-composer__start {
  grid-area: start;
  background: var(--xc-color-primary);
  border-color: var(--xc-color-primary);
  color: var(--xc-color-surface);
  font-weight: 600;
}
.elt-composer__start:disabled { opacity: 0.55; }
.elt-composer__start:hover:not(:disabled) { background: var(--xc-color-primary-hover); color: var(--xc-color-surface); }
.elt-composer__retry { grid-column: 1 / -1; justify-self: start; }
.elt-composer__hint {
  grid-area: hint;
  margin: 0;
  color: var(--xc-color-muted);
  font-size: 12px;
}
.reviewed-template__step {
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
  padding: 1rem 1.1rem;
  border: 1px solid var(--xc-color-border);
  border-radius: 10px;
  background: var(--xc-color-surface-2);
  min-width: 0;
}
.reviewed-template__step h3 {
  margin: 0 0 0.25rem;
  font-size: 1rem;
  color: var(--xc-color-text);
}
.reviewed-template__step > p,
.reviewed-template__limits {
  margin: 0;
  color: var(--xc-color-text-secondary);
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.reviewed-template__step > label,
.reviewed-template__step .classification-results > label,
.classification-region > label {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  margin: 0;
  padding: 0.35rem 0;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.reviewed-template__step > label input[type="checkbox"],
.reviewed-template__step > label input[type="radio"],
.classification-results > label input[type="checkbox"],
.classification-region > label input[type="checkbox"],
.classification-region > label input[type="radio"] {
  flex: 0 0 auto;
  margin-top: 0.2rem;
}
.reviewed-template__step > label input[type="text"],
.reviewed-template__step > label input:not([type]),
.reviewed-template__step input[type="file"],
.reviewed-template__step input[type="number"],
.reviewed-template__step select {
  display: block;
  width: min(100%, 28rem);
  max-width: 100%;
  margin-top: 0.25rem;
  box-sizing: border-box;
}
.reviewed-template input.reviewed-template__version-input[type="file"] { display: none; }
.reviewed-template__version-picker { display: flex; flex-wrap: wrap; align-items: center; gap: var(--xc-space-2); }
.reviewed-template__version-picker span { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
.reviewed-template__step > button,
.reviewed-template__step .classification-results > button {
  align-self: flex-start;
  margin: 0.15rem 0;
}
.reviewed-template__step details {
  margin: 0.25rem 0;
  padding: 0.5rem 0.75rem;
  border: 1px dashed var(--xc-color-border);
  border-radius: 8px;
  background: var(--xc-color-surface);
}
.classification-results,
.classification-region {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  min-width: 0;
}
.classification-region {
  padding: 0.65rem 0.75rem;
  border: 1px solid var(--xc-color-border);
  border-radius: 8px;
  background: var(--xc-color-surface);
}
.reviewed-template__previews {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(12rem, 1fr));
  gap: 0.6rem;
  overflow-x: auto;
}
.reviewed-template__preview {
  border: 1px solid var(--xc-color-border);
  border-radius: 8px;
  padding: 0.5rem;
  max-height: 16rem;
  overflow: auto;
  overflow-wrap: anywhere;
  background: var(--xc-color-surface);
}
.reviewed-template__preview small { display: block; }
.reviewed-template__preview table { border-collapse: collapse; table-layout: fixed; }
.reviewed-template__preview td { border: 1px solid currentColor; white-space: pre-wrap; min-width: 24px; font-size: 11px; }
.reviewed-template__previews--a4 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.85rem;
  overflow: visible;
}
.reviewed-template__preview--a4 {
  appearance: none;
  -webkit-appearance: none;
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  align-items: stretch;
  margin: 0;
  max-height: none;
  padding: 0.65rem;
  text-align: left;
  cursor: pointer;
  border: 2px solid var(--xc-color-border);
  border-radius: 10px;
  background: var(--xc-color-surface-2);
  color: inherit;
  font: inherit;
  overflow: hidden;
}
.reviewed-template__preview--a4:hover { border-color: var(--xc-color-primary-light); }
.reviewed-template__preview--selected {
  border-color: var(--xc-color-primary);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--xc-color-primary) 22%, transparent);
  background: color-mix(in srgb, var(--xc-color-primary) 8%, var(--xc-color-surface));
}
.reviewed-template .reviewed-template__a4-open { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; padding: 0; border: none; text-align: left; background: transparent; }
.reviewed-template__a4-open small { flex-shrink: 0; color: var(--xc-color-primary); }
.reviewed-template .reviewed-template__select-candidate[aria-pressed="true"] { border-color: var(--xc-color-primary); color: var(--xc-color-primary); background: color-mix(in srgb, var(--xc-color-primary) 8%, var(--xc-color-surface)); }
.reviewed-template__a4-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--xc-color-text);
  overflow-wrap: anywhere;
}
.reviewed-template__a4-page {
  aspect-ratio: 210 / 297;
  width: 100%;
  background: white;
  color: black;
  border: 1px solid currentColor;
  box-shadow: var(--xc-shadow-xs);
  padding: 6% 5% 7%;
  overflow: auto;
  display: block;
}
.reviewed-template__a4-page table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
}
.reviewed-template__a4-page td {
  border: 1px solid currentColor;
  white-space: pre-wrap;
  min-width: 18px;
  font-size: 9px;
  color: black;
}
.reviewed-template__a4-meta {
  font-size: 11px;
  color: var(--xc-color-text-secondary);
  line-height: 1.35;
}
.reviewed-template__a4-actions {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  align-items: flex-start;
}
.reviewed-template__a4-hint {
  margin: 0.25rem 0 0;
  font-size: 12px;
  color: var(--xc-color-muted);
}
.reviewed-template__source-ref {
  margin: 0.25rem 0 0.5rem;
}
.reviewed-template__preview--source {
  max-height: 12rem;
}
@media (max-width: 720px) {
  .reviewed-template__previews--a4 { grid-template-columns: 1fr; }
}
.reviewed-template__cells { max-height: 25rem; overflow: auto; display: grid; gap: 0.4rem; margin: 0.8rem 0; }
.reviewed-template__cells label { display: block; overflow-wrap: anywhere; }
@media (max-width: 720px) {
  .reviewed-template,
  .reviewed-template__step { padding: 0.75rem; }
  .elt-composer {
    grid-template-columns: 1fr auto;
    grid-template-areas:
      "attach start"
      "chips chips"
      "prompt send"
      "hint hint";
  }
}

.elt-ingest-progress {
  display: grid;
  gap: 0.55rem;
  margin: 0.5rem 0 0;
  padding: 0.75rem;
  border: 1px solid var(--xc-color-border);
  border-radius: 10px;
  background: var(--xc-color-surface-2);
}
.elt-ingest-progress__row {
  display: grid;
  grid-template-columns: 4.5rem 1fr auto;
  gap: 0.55rem;
  align-items: center;
  font-size: 12px;
}
.elt-ingest-progress__track {
  height: 10px;
  border-radius: 999px;
  background: var(--xc-color-border);
  overflow: hidden;
}
.elt-ingest-progress__fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.25s ease;
}
.elt-ingest-progress__fill--kb { background: var(--xc-color-primary); }
.elt-ingest-progress__fill--biz { background: var(--xc-color-success); }
</style>
