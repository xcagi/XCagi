import { beforeEach, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import type { UiChatMessage } from '@/types/chat-ui'
import { boundedChatMessageCache, localChatCacheRows, localMessagePersistence, samePersistedMessage, useChatMessagePersistence } from './useChatMessagePersistence'
const { save, retryTurn } = vi.hoisted(() => ({ save: vi.fn(), retryTurn: vi.fn() }))
vi.mock('@/api/chat', () => ({ default: { saveMessage: save, retryTurnPersistence: retryTurn } }))
beforeEach(() => save.mockReset())

it.each(['submitted', 'streaming'] as const)('retains active %s rows even with an older saved marker', streamStatus => {
  const rows: UiChatMessage[] = Array.from({ length: 100 }, (_, index) => ({ role: 'ai', content: `message ${index}`, time: '',
    serverMessageId: index + 1, persistence: { id: `server:${index + 1}`, status: 'saved', durable: true } }))
  rows[0].streamStatus = streamStatus
  const cached = boundedChatMessageCache(rows)
  expect(cached).toHaveLength(81)
  expect(cached[0]).toBe(rows[0])
  expect(cached.at(-1)).toBe(rows.at(-1))
  expect(rows).toHaveLength(100)
})

function setup() {
  const messages = ref<UiChatMessage[]>([{ role: 'user', content: '订单 A', time: '12:00', persistence: localMessagePersistence() }])
  let identity = 'owner-a'
  const persist = vi.fn()
  const api = useChatMessagePersistence({
    messages, sessionId: ref('session-a'), scope: () => identity, read: () => messages.value, persist,
    plainText: text => text, html: text => text,
  })
  return { messages, persist, api, changeOwner: () => { identity = 'owner-b'; messages.value = [] } }
}

it('retries only the original persistence envelope with a stable ID after a lost acknowledgement', async () => {
  const state = setup()
  const committed = new Map<string, unknown>()
  save.mockImplementationOnce(async payload => { committed.set(payload.client_message_id, payload); throw new Error('ack lost') })
  await state.api.saveMessage('user', '订单 A')
  const id = state.messages.value[0].persistence!.id
  expect(state.messages.value[0].persistence!.status).toBe('failed')
  let release!: () => void
  save.mockImplementationOnce(payload => new Promise(resolve => {
    committed.set(payload.client_message_id, payload)
    release = () => resolve({ success: true, saved: true, durable: true })
  }))
  const first = state.api.retryMessageSave(id)
  const second = state.api.retryMessageSave(id)
  expect(save).toHaveBeenCalledTimes(2)
  expect(save.mock.calls[1][0]).toEqual(save.mock.calls[0][0])
  expect(state.messages.value[0].persistence!.status).toBe('saving')
  release()
  await Promise.all([first, second])
  expect(committed.size).toBe(1)
  expect(state.messages.value[0].persistence!.status).toBe('saved')
  await state.api.retryMessageSave(id)
  expect(save).toHaveBeenCalledTimes(2)
})

it('does not claim durable saving from an empty, negative or temporary acknowledgement', async () => {
  const state = setup()
  save.mockResolvedValueOnce({ success: false }).mockResolvedValueOnce({ success: true, saved: true, durable: false })
  await state.api.saveMessage('user', '订单 A')
  expect(state.messages.value[0].persistence!.status).toBe('failed')
  await state.api.retryMessageSave(state.messages.value[0].persistence!.id)
  expect(state.messages.value[0].persistence).toMatchObject({ status: 'local', error: expect.stringContaining('未确认持久保存') })
})

it('discards an old owner acknowledgement and cannot retry that message under the new owner', async () => {
  const state = setup()
  let resolve!: (value: unknown) => void
  save.mockReturnValueOnce(new Promise(r => { resolve = r }))
  const pending = state.api.saveMessage('user', '订单 A')
  const id = state.messages.value[0].persistence!.id
  state.changeOwner()
  resolve({ success: true, saved: true, durable: true })
  await pending
  await state.api.retryMessageSave(id)
  expect(state.messages.value).toEqual([])
  expect(state.persist).toHaveBeenCalledTimes(1)
  expect(save).toHaveBeenCalledTimes(1)
})

it.each(['success', 'failure'] as const)('does not restore a deleted session when its pending save settles with %s', async outcome => {
  const state = setup()
  let resolve!: (value: unknown) => void
  let reject!: (reason: Error) => void
  save.mockReturnValueOnce(new Promise((yes, no) => { resolve = yes; reject = no }))
  const pending = state.api.saveMessage('user', '订单 A')
  state.messages.value = []
  if (outcome === 'success') resolve({ success: true, saved: true, durable: true })
  else reject(new Error('ack lost'))
  await pending
  expect(state.messages.value).toEqual([])
  expect(state.persist).toHaveBeenCalledTimes(1)
})

it('updates the surviving original session after switching to another session', async () => {
  const original: UiChatMessage[] = [{ role: 'user', content: '订单 A', time: '12:00', persistence: localMessagePersistence() }]
  const messages = ref(original)
  const sessionId = ref('session-a')
  const cache = new Map<string, UiChatMessage[]>([['session-a', messages.value]])
  const persist = vi.fn((list: UiChatMessage[], sid: string) => { cache.set(sid, list) })
  const api = useChatMessagePersistence({
    messages, sessionId, scope: () => 'owner-a', read: sid => cache.get(sid) || [], persist,
    plainText: text => text, html: text => text,
  })
  let resolve!: (value: unknown) => void
  save.mockReturnValueOnce(new Promise(yes => { resolve = yes }))
  const pending = api.saveMessage('user', '订单 A')
  sessionId.value = 'session-b'
  messages.value = []
  resolve({ success: true, saved: true, durable: true })
  await pending
  expect(messages.value).toEqual([])
  expect(cache.get('session-a')?.[0].persistence?.status).toBe('saved')
  expect(persist).toHaveBeenCalledTimes(2)
  expect(persist).toHaveBeenLastCalledWith(cache.get('session-a'), 'session-a')
})


it('reconciles failed stream replies by turn while keeping other turns and client IDs distinct', () => {
  const local: UiChatMessage = { role: 'ai', content: '处理失败：模型未返回可显示的正文，已停止重复请求。请检查模型服务后重试。', time: '12:00', turnId: 'turn-a', persistence: { id: 'local-a', status: 'local' } }
  const server: UiChatMessage = { role: 'ai', content: '模型未返回可显示的正文，已停止重复请求。请检查模型服务后重试。', time: '12:01', turnId: 'turn-a', persistence: { id: 'server:1', status: 'saved' } }
  expect(samePersistedMessage(local, server, text => text)).toBe(true)
  expect(samePersistedMessage(local, { ...server, turnId: 'turn-b', time: '12:00' }, text => text)).toBe(false)
  expect(samePersistedMessage(local, { ...server, persistence: { id: 'other-client', status: 'saved' } }, text => text)).toBe(false)
  expect(samePersistedMessage({ ...local, turnId: undefined }, { ...server, turnId: undefined }, text => text)).toBe(false)
  expect(samePersistedMessage({ ...local, turnId: undefined }, { ...server, turnId: undefined, time: '12:00' }, text => text)).toBe(true)
})


it('does not normalize failure prefixes in user text or discard unacknowledged legacy saves', () => {
  const local: UiChatMessage = { role: 'user', content: '处理失败：原始输入', time: '12:00', persistence: { id: 'local-user', status: 'local' } }
  const server: UiChatMessage = { role: 'user', content: '原始输入', time: '12:00', persistence: { id: 'server:3', status: 'saved' } }
  expect(samePersistedMessage(local, server, text => text)).toBe(false)
  local.content = server.content
  local.persistence!.request = { role: 'user', content: local.content }
  expect(samePersistedMessage(local, server, text => text)).toBe(false)
  expect(samePersistedMessage({ ...local, turnId: 'turn-a' }, { ...server, turnId: 'turn-a' }, text => text)).toBe(true)
})

it('does not merge a legacy failed reply with an unrelated same-minute successful reply', () => {
  const local: UiChatMessage = { role: 'ai', content: '处理失败：订单 A', time: '12:00', persistence: { id: 'local-b', status: 'local' } }
  const server: UiChatMessage = { role: 'ai', content: '订单 A', time: '12:00', persistence: { id: 'server:1', status: 'saved' } }
  expect(samePersistedMessage(local, server, text => text)).toBe(false)
  expect(samePersistedMessage({ ...local, workflowAction: 'failed' }, server, text => text)).toBe(false)
  expect(samePersistedMessage({ ...local, workflowAction: 'failed' }, { ...server, workflowAction: 'failed' }, text => text)).toBe(true)
  expect(samePersistedMessage({ ...local, content: '订单 B' }, server, text => text)).toBe(false)
})

it('repairs the original whole turn without calling message save or the planner', async () => {
  const state = setup()
  const message = state.messages.value[0]
  message.persistence = { id: 'receipt:turn-1', status: 'failed',
    request: { role: 'ai', content: 'original receipt', turn_id: 'turn-1', expected_revision: 7 } }
  retryTurn.mockResolvedValueOnce({ success: true, saved: true, durable: true })
  await state.api.retryMessageSave('receipt:turn-1')
  expect(retryTurn).toHaveBeenCalledWith('session-a', 'turn-1', 7)
  expect(save).not.toHaveBeenCalled()
  expect(message.persistence.status).toBe('saved')
})


it('retains the original live message but does not persist authenticated draft receipts in local cache', () => {
  const row = { role: 'ai', content: '处理中', draftArtifacts: [{ name: '私有草稿.docx' }] }
  expect(localChatCacheRows([row], 'anonymous', 'conversation')).toEqual([{ role: 'ai', content: '处理中' }])
  expect(row.draftArtifacts).toHaveLength(1)
})

it.each(['anonymous', 'local', 'user:17'])('omits all server-authorized file links from the %s browser cache', scope => {
  const token = { name: 'final.docx', uri: '/api/agent/runs/run/artifacts/file' }
  const row = { role: 'ai', content: 'ready', draftArtifacts: [token], intermediateArtifacts: [token], outputArtifacts: [token] }
  expect(localChatCacheRows([row], scope, 'session')).toEqual([{ role: 'ai', content: 'ready' }])
  expect(row.outputArtifacts).toEqual([token])
})

it.each([undefined, 'turn-a'])('normalizes the new body only once and keeps selection priority (turn %s)', async turnId => {
  const content = '中文 & <tag>\n😀'
  const encoded = '中文 &amp; &lt;tag&gt;<br>😀'
  const row = (id: string, status: 'local' | 'saved' | 'failed' | 'saving', role: 'user' | 'ai' = 'user', turn = 'turn-a'): UiChatMessage => ({
    role, turnId: turn, content: encoded, time: '', persistence: {
      id, status, ...(['failed', 'saving'].includes(status) ? { request: { role, content } } : {}),
    },
  })
  const messages = ref<UiChatMessage[]>([
    row('old-local', 'local'), row('preferred-local', 'local'), row('failed', 'failed'),
    row('saving', 'saving'), row('saved', 'saved'), row('other-role', 'local', 'ai'),
    row('other-turn-saved', 'saved', 'user', 'turn-b'),
  ])
  const html = vi.fn(() => encoded)
  const plainText = vi.fn((text: string) => text.replace(/<br>/g, '\n')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'))
  const { saveMessage } = useChatMessagePersistence({
    messages, sessionId: ref('session-a'), scope: () => 'owner-a', read: () => messages.value,
    persist: vi.fn(), plainText, html,
  })
  save.mockResolvedValueOnce({ success: true, saved: true, durable: true })
  await saveMessage('user', content, undefined, turnId ? { turnId } : undefined)
  expect(html).toHaveBeenCalledTimes(1)
  expect(save.mock.calls[0][0]).toMatchObject({ client_message_id: 'preferred-local', content })
  expect(messages.value).toHaveLength(7)
  expect(messages.value[0].persistence?.status).toBe('local')
})

it('does not normalize a new body when there are no role/turn candidates', async () => {
  const messages = ref<UiChatMessage[]>([
    { role: 'ai', content: 'same', time: '', turnId: 'turn-a' },
    { role: 'user', content: 'same', time: '', turnId: 'turn-b' },
  ])
  const plainText = vi.fn((text: string) => text)
  const html = vi.fn((text: string) => text)
  const { saveMessage } = useChatMessagePersistence({
    messages, sessionId: ref('session-a'), scope: () => 'owner-a', read: () => messages.value,
    persist: vi.fn(), plainText, html,
  })
  save.mockResolvedValueOnce({ success: true, saved: true, durable: true })
  await saveMessage('user', 'same', undefined, { turnId: 'turn-a' })
  expect(plainText).not.toHaveBeenCalled()
  expect(html).toHaveBeenCalledTimes(1) // Only create the new row.
  expect(messages.value).toHaveLength(3)
})

it('reuses an empty normalized target and retains failed/saving fallback order', async () => {
  const messages = ref<UiChatMessage[]>([
    { role: 'user', content: '<b></b>', time: '', persistence: { id: 'failed', status: 'failed', request: { role: 'user', content: '<b></b>' } } },
    { role: 'user', content: '<b></b>', time: '', persistence: { id: 'saving', status: 'saving', request: { role: 'user', content: '<b></b>' } } },
    { role: 'user', content: '<b></b>', time: '', persistence: { id: 'saved', status: 'saved' } },
  ])
  const html = vi.fn((text: string) => text)
  const { saveMessage } = useChatMessagePersistence({
    messages, sessionId: ref('session-a'), scope: () => 'owner-a', read: () => messages.value,
    persist: vi.fn(), plainText: text => new DOMParser().parseFromString(text, 'text/html').body.textContent || '', html,
  })
  save.mockResolvedValueOnce({ success: true, saved: true, durable: true })
  await saveMessage('user', '<b></b>')
  expect(html).toHaveBeenCalledTimes(1)
  expect(save.mock.calls[0][0]).toMatchObject({ client_message_id: 'saving' })
  expect(messages.value).toHaveLength(3)
})

it('allows a manual retry after a synchronous save adapter failure', async () => {
  const state = setup()
  save.mockImplementationOnce(() => { throw new Error('adapter unavailable') })
    .mockResolvedValueOnce({ success: true, saved: true, durable: true })
  await state.api.saveMessage('user', '订单 A')
  const message = state.messages.value[0]
  expect(message.persistence?.status).toBe('failed')
  await state.api.retryMessageSave(message.persistence!.id)
  expect(save).toHaveBeenCalledTimes(2)
  expect(save.mock.calls[1][0]).toEqual(save.mock.calls[0][0])
  expect(message.persistence?.status).toBe('saved')
})
