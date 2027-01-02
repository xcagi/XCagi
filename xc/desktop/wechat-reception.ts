import { app, dialog, type Session, type WebContents } from 'electron'
import { execFile, spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createHash, createHmac, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, promises as fs } from 'node:fs'
import { request as httpRequest } from 'node:http'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { desktopWorkspaceToken } from './backend-env'
import { DEFAULT_PORT } from './desktop-config'
import { ownerAnswer, answerParts, ownerPeer, ownerChatBody, receptionCookie, receptionOwner, sameReceptionOwner, ReceptionLease, type ReceptionShell } from './wechat-owner-auth'

type Data = Record<string, unknown>
type Item = { t: string; x: number; y: number; w: number; h: number; selfMsg?: boolean; orange?: boolean }
type Badge = { x: number; y: number; count: number }
type Scan = { ok: boolean; error?: string; width: number; height: number; items: Item[]; badges?: Badge[]; inputTop?: number }
type Watch = { ok: boolean; error?: string; width: number; height: number; badges?: Badge[]; chatTabActive?: boolean }
type ProcessedState = { processed: Record<string, { fp: string; ts: number; text?: string }> }

const execFileAsync = promisify(execFile)
const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))
const MODEL_PATH = '/api/desktop/automation/wechat-reception'
const OUTBOX_PATH = '/api/desktop/automation/wechat-outbox'
const OUTBOX_ACK_PATH = '/api/desktop/automation/wechat-outbox/ack'
const LOCAL_INBOX_PATH = '/api/desktop/automation/wechat-local-inbox'
const LOCAL_DB_ONLY = process.env.XCAGI_WECHAT_LOCAL_DB_ONLY === '1'

function cleanTitle(title: string): string {
  return title.trim().replace(/\s*[（(]\s*\d{1,6}\s*[）)]\s*$/, '').trim()
}
function stripDots(text: string): string {
  return text.replace(/(\.\.\.|…)+\s*$/, '').trim()
}
function isNoise(t: string): boolean {
  const s = t.trim()
  return /^\d{1,2}:\d{2}$/.test(s) || /^\d{1,2}月\d{1,2}日/.test(s) || /^星期[一二三四五六日]/.test(s) || /^昨天/.test(s)
    || s === '发送' || s === 'Q' || s === '①' || /^[•…·×\s]+$/.test(s) || /撤回了一条消息|已撤回/.test(s)
    || /^通话时长/.test(s) || /^\[.*\]$/.test(s) || /^［.*］$/.test(s) || /对方已取消/.test(s)
    || /^\d+(\.\d+)?\s*[KMG]B?$/i.test(s) || s.includes('微信电脑版')
    || /按住鼠标|可转文字|转文字|按住说话|松开发送|发送\(S\)/.test(s)
}

function scanInputTop(scan: Scan): number {
  return typeof scan.inputTop === 'number' && scan.inputTop > 120 ? scan.inputTop : scan.height - 148
}

function compact(s: string): string {
  return s.replace(/\s+/g, '')
}

export function findPaneLeft(scan: { width: number; height: number; items: Item[] }): number {
  // Conversation list right edge is derived from timestamp cells next to name rows, so it follows window resizes.
  const names = scan.items.filter(it =>
    it.x >= 105 && it.x <= 130 && it.y >= 60 && it.y < scan.height - 16 && it.t.trim().length >= 1)
  let maxRight = 0
  for (const n of names) {
    const sibs = scan.items.filter(s =>
      s !== n && Math.abs(s.y - n.y) <= 4 && s.x > 140 && s.x < 480 && s.w >= 12)
    if (sibs.length) maxRight = Math.max(maxRight, ...sibs.map(s => s.x + s.w))
  }
  if (maxRight > 0) return Math.round(maxRight + 6)
  return Math.min(Math.round(scan.width * 0.32), 205)
}

export function chatPaneRight(scan: Scan, paneLeft: number): number {
  // WeChat 4.x may keep a third panel (e.g. Tencent News) open on the right; keep replies inside the middle chat pane.
  const heads = scan.items.filter(it => it.x > paneLeft + 380 && it.y < 42 && it.h >= 13 && it.w >= 30)
  if (heads.length) return Math.min(...heads.map(it => it.x)) - 32
  return scan.width
}

export function headerTitle(scan: Scan, paneLeft: number): string {
  const right = chatPaneRight(scan, paneLeft)
  const items = scan.items
    .filter(it => it.x >= paneLeft && it.x < right && it.y < 42 && it.h >= 13 && it.w >= 18 && !/^[Q…•·×\s]+$/.test(it.t))
    .sort((a, b) => a.x - b.x)
  return (items[0]?.t || '').trim()
}

export function titleMatches(target: string, actual: string): boolean {
  const a = stripDots(cleanTitle(target)), b = stripDots(cleanTitle(actual))
  if (!a || !b) return false
  if (a === b) return true
  if (a.length >= 2 && b.startsWith(a)) return true
  if (b.length >= 2 && a.startsWith(b)) return true
  return false
}

function normalizeName(text: string): string {
  return stripDots(cleanTitle(text)).replace(/\s+/g, '').toLowerCase()
}
export function allowMatch(name: string, allow: string[]): boolean {
  const a = normalizeName(name)
  if (!a) return false
  return allow.some(g => {
    const b = normalizeName(g)
    if (!b) return false
    if (a === b) return true
    if (b.length >= 2 && a.startsWith(b)) return true
    if (a.length >= 2 && b.startsWith(a)) return true
    return false
  })
}

export interface CsImConfig {
  enabled: boolean
  auto_reply_enabled: boolean
  wechat_dm: boolean
  wechat_contacts: string[]
  follow_allowlist: boolean
  wechat_groups: string[]
  wechat_group_keywords: string[]
  wechat_all_groups: boolean
  exclude_contacts: string[]
  exclude_group_keywords: string[]
  group_cooldown_sec: number
}

const CS_GROUP_KEYWORDS_DEFAULT = ['客户', '客服', '售后', '咨询', '对接', '服务群', '交流群', 'AI']
const CS_EXCLUDE_CONTACTS_DEFAULT = ['文件传输助手', '微信团队', '腾讯新闻', '騰訊新聞', '微信支付', '服务通知', 'QQ邮箱提醒']
const CS_EXCLUDE_GROUP_KW_DEFAULT = ['家人', '家庭', '亲友', '同学', '老乡', '闺蜜', '兄弟', '姐妹', '游戏', '娱乐']

export function parseCsImConfig(raw: unknown): CsImConfig {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const list = (v: unknown, def: string[]) => Array.isArray(v) ? v.map(String).map(s => s.trim()).filter(Boolean).slice(0, 50) : [...def]
  const bool = (v: unknown, def: boolean) => typeof v === 'boolean' ? v : def
  const cd = Number(r.group_cooldown_sec)
  return {
    enabled: bool(r.enabled, true),
    auto_reply_enabled: bool(r.auto_reply_enabled, true),
    wechat_dm: bool(r.wechat_dm, false),
    wechat_contacts: list(r.wechat_contacts, []),
    follow_allowlist: bool(r.follow_allowlist, true),
    wechat_groups: list(r.wechat_groups, []),
    wechat_group_keywords: list(r.wechat_group_keywords, CS_GROUP_KEYWORDS_DEFAULT),
    wechat_all_groups: bool(r.wechat_all_groups, false),
    exclude_contacts: list(r.exclude_contacts, CS_EXCLUDE_CONTACTS_DEFAULT),
    exclude_group_keywords: list(r.exclude_group_keywords, CS_EXCLUDE_GROUP_KW_DEFAULT),
    group_cooldown_sec: Number.isFinite(cd) ? Math.max(3, Math.min(600, cd)) : 20,
  }
}

function csNameMatch(name: string, patterns: string[]): boolean {
  return allowMatch(name, patterns)
}

export function csIsExplicitContact(title: string, cfg: CsImConfig): boolean {
  return csNameMatch(title, cfg.wechat_contacts)
}

export function csExcludedContact(title: string, cfg: CsImConfig): boolean {
  const explicit = csIsExplicitContact(title, cfg) || csNameMatch(title, cfg.wechat_groups)
  if (/(公众号|服务号|小程序|新闻|新聞|搜一搜)/.test(title) && !explicit) return true
  if (title.trim().startsWith('六搜') && !explicit) return true
  return csNameMatch(title, cfg.exclude_contacts) && !explicit
}

export function csGroupTargetMatch(title: string, cfg: CsImConfig): boolean {
  if (csExcludedContact(title, cfg)) return false
  const clean = cleanTitle(title)
  if (csNameMatch(clean, cfg.wechat_groups)) return true
  if (cfg.wechat_all_groups) return true
  const low = clean.toLowerCase()
  if (cfg.exclude_group_keywords.some(k => k && low.includes(k.toLowerCase()))) return false
  return cfg.wechat_group_keywords.some(k => k && low.includes(k.toLowerCase()))
}

export function localInboxBatch(items: Data[], prevTs = 0, now = Date.now()): { raw: Data; text: string } | null {
  const valid = items
    .map(item => ({ item, text: String(item.text || '').trim(), ct: Number(item.create_time || 0) }))
    .filter(x => x.text.length > 0 && (prevTs ? (!x.ct || x.ct * 1000 > prevTs) : (!x.ct || now - x.ct * 1000 <= 6 * 60 * 60_000)))
    .sort((a, b) => (a.ct - b.ct) || (Number(a.item.local_id || 0) - Number(b.item.local_id || 0)))
  if (!valid.length) return null
  const last = valid[valid.length - 1]
  const batch = last.ct ? valid.filter(x => x.ct >= last.ct - 600).slice(-4) : valid.slice(-4)
  return { raw: last.item, text: batch.map(x => x.text).join('\n') }
}

export function csShouldHandleChat(title: string, isGroup: boolean, cfg: CsImConfig, allow: string[]): boolean {
  if (csExcludedContact(title, cfg)) return false
  if (csIsExplicitContact(title, cfg)) return isGroup ? csGroupTargetMatch(title, cfg) : true
  if (allowMatch(title, allow)) return true
  if (!cfg.enabled || !cfg.auto_reply_enabled) return false
  if (isGroup) return csGroupTargetMatch(title, cfg)
  return cfg.wechat_dm && !cleanTitle(title).includes('群')
}

export function csUnreadCandidate(name: string, cfg: CsImConfig, allow: string[]): boolean {
  if (csExcludedContact(name, cfg)) return false
  if (csIsExplicitContact(name, cfg)) return true
  if (allowMatch(name, allow)) return true
  if (!cfg.enabled || !cfg.auto_reply_enabled) return false
  if (csGroupTargetMatch(name, cfg)) return true
  if (name.includes('群')) return false
  return cfg.wechat_dm
}

export function isGroupChatTitle(scan: Scan, paneLeft: number, title: string, cfg: CsImConfig): boolean {
  const clean = cleanTitle(title)
  if (csNameMatch(clean, cfg.wechat_groups) || clean.includes('群')) return true
  const header = scan.items
    .filter(it => it.x >= paneLeft && it.x < paneLeft + 430 && it.y < 42)
    .sort((a, b) => a.x - b.x)
    .map(it => it.t)
    .join(' ')
  if (/[（(]\s*\d{1,6}\s*[）)]/.test(header) || /[（(]\s*\d{1,6}\s*[）)]/.test(title)) return true
  return false
}

export function findUnreadTargets(scan: Scan): { name: string; rowY: number; key: string }[] {
  const paneLeft = findPaneLeft(scan)
  const names = scan.items.filter(it =>
    it.x >= 105 && it.x <= 130 && it.t.trim().length >= 1
    && scan.items.some(sib => sib !== it && sib.x >= paneLeft - 85 && sib.x <= paneLeft - 2 && Math.abs(sib.y - it.y) <= 4 && sib.w >= 14),
  )
  const out: { name: string; rowY: number; key: string }[] = []
  for (const b of scan.badges || []) {
    const near = names
      .filter(it => Math.abs(it.y - b.y) <= 11)
      .sort((a, c) => Math.abs(a.y - b.y) - Math.abs(c.y - b.y))
    if (!near.length) continue
    const rowY = Math.round(near[0].y + 14)
    out.push({ name: near[0].t, rowY, key: `${rowY}:${near[0].t}` })
  }
  return out.sort((a, b) => a.rowY - b.rowY)
}

export type ChatLine = { self: boolean; card: boolean; text: string; top: number; bottom: number; x: number; right: number }

export function buildChatLines(scan: Scan, paneLeft: number, paneRight = scan.width): ChatLine[] {
  const topLimit = scanInputTop(scan) - 6
  const items = scan.items
    .filter(it => it.x > paneLeft + 30 && it.x < paneRight && it.y > 48 && it.y + it.h < topLimit && !isNoise(it.t))
    .sort((a, b) => a.y - b.y || a.x - b.x)
  const lines: ChatLine[] = []
  for (const it of items) {
    const p = lines[lines.length - 1]
    const gap = p ? it.y - p.bottom : 999
    if (it.orange) {
      // 同一张橙色转账/红包卡片的标题、金额、状态与底部「微信转账」footer 拼成一条，避免只剩卡片底部小字
      if (p && p.card && p.self === !!it.selfMsg && gap <= 22 && it.x - p.right <= 35 && p.x - (it.x + it.w) <= 35) {
        p.text += ' ' + it.t
        p.bottom = Math.max(p.bottom, it.y + it.h)
        p.top = Math.min(p.top, it.y)
        p.x = Math.min(p.x, it.x)
        p.right = Math.max(p.right, it.x + it.w)
      } else {
        lines.push({ self: !!it.selfMsg, card: true, text: it.t, top: it.y, bottom: it.y + it.h, x: it.x, right: it.x + it.w })
      }
      continue
    }
    if (p && !p.card && p.self === !!it.selfMsg && Math.abs(it.x - p.x) < 14 && gap <= 13) {
      p.text += ' ' + it.t
      p.bottom = Math.max(p.bottom, it.y + it.h)
      p.right = Math.max(p.right, it.x + it.w)
    } else {
      lines.push({ self: !!it.selfMsg, card: false, text: it.t, top: it.y, bottom: it.y + it.h, x: it.x, right: it.x + it.w })
    }
  }
  return lines
}

export function chatLineMessage(l: ChatLine): string {
  const t = l.text.trim()
  if (!l.card) return t
  return `${l.self ? '[我方发出转账/红包卡片（我方付钱给对方，属于发钱支出）]' : '[对方发来转账/红包卡片（对方付钱给我方，属于收钱方向）]'} ${t}`
}

export function latestIncoming(scan: Scan, paneLeft: number, paneRight = scan.width): { text: string; history: string[] } | null {
  const lines = buildChatLines(scan, paneLeft, paneRight)
  if (!lines.length) return null
  const bottom = lines[lines.length - 1]
  if (bottom.self) return null
  const last = chatLineMessage(bottom)
  if (!last || (!bottom.card && /^\[.*\]$/.test(last))) return null
  return { text: last.slice(0, 600), history: lines.slice(-8).map(l => `${l.self ? '我' : '对方'}：${chatLineMessage(l)}`) }
}

class AgentClient {
  private proc: ChildProcessWithoutNullStreams | undefined
  private buffer = ''
  private nextId = 1
  private waiters = new Map<number, { resolve: (v: Data) => void; reject: (e: Error) => void; timer: NodeJS.Timeout }>()
  private queue: Promise<unknown> = Promise.resolve()
  constructor(private readonly bin: () => Promise<string>) {}
  request<T extends Data>(cmd: string, args: string[] = [], timeoutMs = 20_000): Promise<T> {
    const run = async (): Promise<T> => {
      const bin = await this.bin()
      if (!this.proc || this.proc.exitCode !== null || this.proc.killed) this.spawn(bin)
      const id = this.nextId++
      return await new Promise<T>((resolve, reject) => {
        const timer = setTimeout(() => {
          this.waiters.delete(id)
          reject(new Error('微信助手响应超时，请保持微信窗口可见'))
          // Kill the stuck native capture so ScreenCaptureKit is not blocked for later requests.
          this.close()
        }, timeoutMs)
        this.waiters.set(id, { resolve: resolve as (v: Data) => void, reject, timer })
        try { this.proc!.stdin.write(JSON.stringify({ id, cmd, args }) + '\n') }
        catch { clearTimeout(timer); this.waiters.delete(id); reject(new Error('微信助手连接已断开')) }
      })
    }
    const p = this.queue.then(run, run)
    this.queue = p.catch(() => undefined)
    return p as Promise<T>
  }
  private spawn(bin: string) {
    const proc = spawn(bin, ['daemon'], { stdio: ['pipe', 'pipe', 'pipe'] })
    proc.stderr.on('data', () => {})
    this.proc = proc
    this.buffer = ''
    proc.stdout.setEncoding('utf8')
    proc.stdout.on('data', (chunk: string) => {
      this.buffer += chunk
      let idx = this.buffer.indexOf('\n')
      while (idx >= 0) {
        const line = this.buffer.slice(0, idx).trim()
        this.buffer = this.buffer.slice(idx + 1)
        idx = this.buffer.indexOf('\n')
        if (!line) continue
        try {
          const msg = JSON.parse(line) as Data & { id?: number }
          const waiter = msg.id !== undefined ? this.waiters.get(msg.id) : undefined
          if (waiter) { clearTimeout(waiter.timer); this.waiters.delete(msg.id!); waiter.resolve(msg) }
        } catch { /* 忽略无法解析的输出行 */ }
      }
    })
    const failAll = () => {
      if (this.proc === proc) this.proc = undefined
      for (const [id, waiter] of this.waiters) { clearTimeout(waiter.timer); waiter.reject(new Error('微信助手已退出')); this.waiters.delete(id) }
    }
    proc.on('exit', failAll)
    proc.on('error', failAll)
  }
  close() {
    if (!this.proc) return
    try { this.proc.kill() } catch { /* 忽略退出异常 */ }
    this.proc = undefined
  }
}

// Only explicitly classified transport failures are transient.  Never infer
// authentication status from an error string or relax the identity checks.
export class ReceptionBackendUnavailable extends Error {}
const IDLE_RECOVERY_LIMIT_MS = 60_000
function idleRecoveryTimeValid(now: number, since: number | undefined): boolean {
  return since === undefined || (now >= since && now - since < IDLE_RECOVERY_LIMIT_MS)
}
export function idleReceptionRecoveryAllowed(error: unknown, now: number, since: number | undefined,
  sameSession: boolean, active: boolean): boolean {
  return active && sameSession && error instanceof ReceptionBackendUnavailable &&
    idleRecoveryTimeValid(now, since)
}

type Transcript = { target: string; peer: string; window: string; rows: string[] }
const sha256 = (value: string | Buffer) => createHash('sha256').update(value).digest('hex')
const digest = (v: unknown): v is string => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v)
function transcript(value: unknown, target: string): Transcript {
  const t = value as Transcript
  if (!t || t.target !== target || !digest(t.peer) || !digest(t.window) || !Array.isArray(t.rows) ||
      t.rows.length > 4096 || !t.rows.every(digest) || new Set(t.rows).size !== t.rows.length) {
    throw new Error('无法核实完整会话')
  }
  return t
}

async function dispatchClaim(item: Data, current: () => Promise<Buffer>, agent: AgentClient,
                             ack: (body: Data) => Promise<Data>): Promise<boolean> {
  const { id, claim_id, binding, order_id, target, text, files, authorization } = item
  const scope: Data = { id, claim_id, binding, order_id }
  const active = async () => {
    const raw = await current()
    const names = JSON.parse(raw.toString('utf8'))
    if (sha256(raw) !== authorization || !Array.isArray(names) || !names.every(n => typeof n === 'string') ||
        typeof target !== 'string' || !target || /…|\.\.\.|[\p{C}]/u.test(target) ||
        !names.includes(target) || names.filter(n => n.trim().normalize('NFKC').toLowerCase() ===
          target.normalize('NFKC').toLowerCase()).length !== 1) throw new Error('授权目标已变更或不唯一')
  }
  let submitted = false
  try {
    if (!digest(binding) || !claim_id || !order_id || item.kind !== 'chat' || item.status !== 'sending' ||
        typeof target !== 'string' || typeof text !== 'string' || !Array.isArray(files) ||
        (!text && !files.length) || !files.every(f => typeof f === 'string' && f.startsWith('/'))) return false
    const parts = [...(text ? [{ kind: 'text', value: text }] : []), ...files.map(value => ({ kind: 'file', value }))]
    await active()
    const capture = await agent.request('outboxInspect', [JSON.stringify(scope), target])
    if (capture.ok !== true || capture.status !== 'identified' || capture.claim_id !== claim_id) throw new Error()
    const before = transcript(capture.before, target)
    if (before.rows.length + parts.length > 4096) throw new Error()
    await active()
    const expected = parts.map(({ kind, value }) => ({ kind, sha256: sha256(value) }))
    const ready = await ack({ ...scope, status: 'prepare', before, parts: expected })
    if (ready.ok !== true || ready.id !== id || ready.status !== 'prepared' ||
        typeof ready.dispatch_id !== 'string' || !/^[a-f0-9]{32}$/.test(ready.dispatch_id)) throw new Error()
    scope.dispatch_id = ready.dispatch_id
    let after = before
    const results = []
    for (const [index, part] of parts.entries()) {
      await active()
      if (part.kind === 'file') {
        const stat = await fs.lstat(part.value, { bigint: true })
        const versions = item.file_versions
        if (!stat.isFile() || !Array.isArray(versions) ||
            versions[index - Number(Boolean(text))] !== [stat.dev, stat.ino, stat.size, stat.mtimeNs].join(':')) throw new Error()
      }
      const observed = await agent.request('outboxSend', [JSON.stringify(scope), String(index), part.kind, part.value])
      const next = transcript(observed.after, target)
      const fields = ['id', 'ok', 'status', 'claim_id', 'dispatch_id', 'direction', 'kind', 'value', 'row', 'after']
      if (Object.keys(observed).some(key => !fields.includes(key)) ||
          observed.ok !== true || observed.status !== 'observed' ||
          observed.claim_id !== claim_id || observed.dispatch_id !== ready.dispatch_id ||
          observed.direction !== 'outbound' || observed.value !== part.value || observed.kind !== part.kind ||
          next.peer !== before.peer || next.window !== before.window || next.rows.length !== after.rows.length + 1 ||
          !after.rows.every((row, i) => row === next.rows[i]) || observed.row !== next.rows.at(-1)) throw new Error()
      results.push({ row: observed.row, kind: observed.kind, direction: observed.direction, sha256: sha256(observed.value as string) })
      after = next
    }
    await active()
    submitted = true
    const saved = await ack({ ...scope, status: 'sent', ok: true, message_sent: true, after, results })
    return saved.ok === true && saved.id === id && saved.status === 'sent' && saved.message_sent === true &&
      saved.recipient_received === false && saved.recipient_confirmed === false
  } catch {
    // No replay of a part, even when the last ACK response was lost.
    if (!submitted) await ack({ ...scope, status: 'unknown', ok: false, message_sent: false }).catch(() => {})
    return false
  }
}

function callBackend(method: 'GET' | 'POST', path: string, body: Data, cookie: string, csrf: string, activeModId: string, timeoutMs: number, shell: ReceptionShell, generation = ''): Promise<Data> {
  return new Promise((resolve, reject) => {
    const payload = method === 'POST' ? Buffer.from(JSON.stringify(body)) : undefined
    const requested = method === 'GET' && path === OUTBOX_PATH && typeof body.request_id === 'string' ? body.request_id : ''
    const signature = createHmac('sha256', desktopWorkspaceToken)
      .update(`xcagi-admin-v1:${method}:${path}`).digest('hex')
    const req = httpRequest({
      host: '127.0.0.1', port: DEFAULT_PORT, path, method,
      headers: {
        ...(method === 'POST' && payload ? { 'Content-Type': 'application/json', 'Content-Length': payload.length } : {}),
        'X-XCAGI-Local-Admin': signature,
        ...(generation ? {
          'X-XCAGI-Outbox-Generation': generation,
          ...(requested ? { 'X-XCAGI-Outbox-Item': requested } : {}),
          'X-XCAGI-Outbox-Proof': createHmac('sha256', desktopWorkspaceToken)
            .update(`xcagi-outbox-v2:${method}:${path}:${generation}:`).update(requested ? requested + ':' : '').update(payload ?? '').digest('hex'),
        } : {}),
        ...(method === 'POST' ? { 'X-CSRF-Token': csrf } : {}),
        'X-XCMAX-Client-Shell': shell,
        'Cookie': cookie,
        ...(activeModId ? { 'X-XCAGI-Active-Mod-Id': activeModId } : {}),
      },
    }, res => {
      const chunks: Buffer[] = []
      res.on('data', c => chunks.push(c))
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8')
        if ([502, 503, 504].includes(res.statusCode || 0)) return reject(new ReceptionBackendUnavailable('本机后端暂不可达'))
        if ((res.statusCode || 500) >= 400) return reject(new Error(`后端接口返回 ${res.statusCode}：${text.slice(0, 80)}`))
        try { resolve(JSON.parse(text) as Data) }
        catch { reject(new Error('后端接口响应格式异常')) }
      })
    })
    req.setTimeout(timeoutMs, () => req.destroy(new ReceptionBackendUnavailable('小X后端接口超时')))
    req.on('error', (error: NodeJS.ErrnoException) => {
      if (['ECONNREFUSED', 'ECONNRESET', 'ETIMEDOUT', 'EHOSTUNREACH'].includes(error.code || '')) {
        reject(new ReceptionBackendUnavailable('本机后端暂不可达'))
      } else reject(error)
    })
    if (payload) req.end(payload)
    else req.end()
  })
}

const receptionLease = new ReceptionLease()

export function wechatReception(admin: WebContents, live: () => boolean, recover: () => Promise<void>, shell: ReceptionShell, session?: Session, owner?: WebContents) {
  let running = false
  let busy = false
  let starting = false
  let cancelStart: (() => void) | undefined
  let generation = ''
  let activation: symbol | undefined
  let loopTimer: NodeJS.Timeout | undefined
  let buildPromise: Promise<string> | undefined
  let lastStatus = '微信自动回复未开启'
  let lastEmitted = ''
  let lastScanSig = ''
  let nextScanAt = 0
  let lastTabClickAt = 0
  let lastScrollTopAt = 0
  let lastOpenCheckAt = 0
  const logs: string[] = []
  const cooldowns = new Map<string, number>()
  const lastHandledText = new Map<string, { text: string; ts: number }>()
  const failBackoffs = new Map<string, number>()
  const attemptCounts = new Map<string, number>()
  let lastOutboxAt = 0
  const agent = new AgentClient(binary)

  const allowFile = () => join(app.getPath('userData'), 'wechat-allowlist.json')
  const stateFile = () => join(app.getPath('userData'), 'wechat-state.json')
  const logFile = () => join(app.getPath('userData'), 'wechat-reception.log')

  function emit(force = false) {
    const snapshot = JSON.stringify({ running, status: lastStatus, logs })
    if (!force && snapshot === lastEmitted) return
    lastEmitted = snapshot
    if (!admin.isDestroyed()) admin.send('xcagi:wechat-event', { running, status: lastStatus, logs })
  }

  function addLog(text: string) {
    const now = new Date()
    const stamp = [now.getHours(), now.getMinutes(), now.getSeconds()].map(n => String(n).padStart(2, '0')).join(':')
    const line = `${stamp} ${text}`
    logs.push(line)
    if (logs.length > 30) logs.shift()
    void fs.appendFile(logFile(), line + '\n').catch(() => {})
  }

  function setStatus(text: string, log?: string) {
    if (log) addLog(log)
    const changed = text !== lastStatus
    lastStatus = text
    if (changed || log) emit()
  }

  // A reception run is bound to the verified owner that explicitly started it.
  // Do not read historical or other-channel auth caches; their owner is not established.
  let boundOwner: ReturnType<typeof receptionOwner> | undefined
  let lastIdentityCheck = 0
  let idlePausedSince: number | undefined
  let idleProbeStarted = false
  let ownerLink: { title: string; peer: string; since: number } | undefined
  let verifiedSid = ''

  function assertActive() {
    if (!running || !receptionLease.owns(activation)) throw new Error('微信接待已经停止')
  }

  function releaseIfDrained() {
    if (running || busy || starting) return
    receptionLease.release(activation)
    generation = ''
    activation = undefined
    ownerLink = undefined
    boundOwner = undefined
    verifiedSid = ''
    lastIdentityCheck = 0
    idlePausedSince = undefined
    idleProbeStarted = false
  }

  async function verifiedSession() {
    const source = session ?? admin.session
    const current = receptionCookie(shell, await source.cookies.get({ url: `http://127.0.0.1:${DEFAULT_PORT}/` }))
    const cookie = `${current.name}=${current.sid}; csrf_token=${encodeURIComponent(current.csrf)}`
    const result = await callBackend('GET', '/api/auth/me', {}, cookie, current.csrf, '', 10_000, shell)
    return { cookie, csrf: current.csrf, sid: current.sid, identity: receptionOwner(shell, result) }
  }

  async function sessionAuth(allowDrainingAck = false, idleSameSession = false) {
    const token = activation
    const expected = boundOwner
    try {
      if (idlePausedSince !== undefined && !idleSameSession) throw new Error('微信接待正在暂停核实身份')
      if (!receptionLease.owns(token) || !expected || (!running && !allowDrainingAck)) {
        throw new Error('微信接待已经停止')
      }
      const auth = await verifiedSession()
      if (activation !== token || !receptionLease.owns(token) ||
          (!running && !allowDrainingAck) || !sameReceptionOwner(expected, auth.identity) ||
          (idlePausedSince !== undefined && (auth.sid !== verifiedSid || !idleRecoveryTimeValid(Date.now(), idlePausedSince)))) {
        throw new Error('微信接待账号已变化，请在正确工作台重新开启接待')
      }
      lastIdentityCheck = Date.now()
      if (verifiedSid !== auth.sid) ownerLink = undefined
      verifiedSid = auth.sid
      return auth
    } catch (err) {
      // Business polls can hit a transient backend outage via sessionAuth(idleSameSession=false)
      // before checkIdleIdentity pauses; enter the same bounded pause if the session cookie is
      // unchanged. 401/403, owner change and cookie change still stop below.
      const active = running && activation === token && receptionLease.owns(token)
      const pauseErr = err instanceof ReceptionBackendUnavailable ||
        (err instanceof Error && err.message === '微信接待正在暂停核实身份')
      if (active && pauseErr) {
        let sameCookie = false
        try {
          const source = session ?? admin.session
          const cookie = receptionCookie(shell, await source.cookies.get({ url: `http://127.0.0.1:${DEFAULT_PORT}/` }))
          sameCookie = Boolean(verifiedSid) && cookie.sid === verifiedSid
        } catch { sameCookie = false }
        const withinWindow = idlePausedSince === undefined || idleRecoveryTimeValid(Date.now(), idlePausedSince)
        if (sameCookie && withinWindow) {
          if (idlePausedSince === undefined) {
            idlePausedSince = Date.now()
            setStatus('微信接待已暂停 · 正在核实原会话连接')
            if (recover && !idleProbeStarted) {
              idleProbeStarted = true
              void recover().catch(() => { /* live() and the bounded identity gate remain authoritative */ })
            }
          }
          throw err
        }
      }
      if (!(idleSameSession && idleReceptionRecoveryAllowed(err, Date.now(), idlePausedSince, true,
        running && activation === token && receptionLease.owns(token)))) {
        if (activation === token && receptionLease.owns(token)) stop('接待所属账号已退出或无法核实，请重新开启')
      }
      throw err
    }
  }

  async function checkIdleIdentity() {
    assertActive()
    // Cookie absence/change is checked on every poll, but a stable session does
    // not need a separate /me HTTP roundtrip for every 250ms idle iteration.
    try {
      const source = session ?? admin.session
      const cookie = receptionCookie(shell, await source.cookies.get({ url: `http://127.0.0.1:${DEFAULT_PORT}/` }))
      assertActive()
      // While paused a different session must be explicitly enabled again,
      // even if it happens to belong to the previous account.
      if (idlePausedSince !== undefined && (cookie.sid !== verifiedSid || !idleRecoveryTimeValid(Date.now(), idlePausedSince))) {
        throw new Error('原接待会话已变化或恢复超时')
      }
      const sameSession = cookie.sid === verifiedSid
      try {
        const wasDisconnected = !live()
        if (wasDisconnected) {
          // The existing caller's recovery is a verified backend ping, not a
          // process restart.  Invoke it once per bounded pause and do not wait
          // for it here: a delayed result must not extend the pause deadline
          // or independently resume any stopped reception.
          if (!sameSession) throw new Error('原接待会话已变化')
          idlePausedSince ??= Date.now()
          setStatus('微信接待已暂停 · 正在核实原会话连接')
          if (recover && !idleProbeStarted) {
            idleProbeStarted = true
            void recover().catch(() => { /* live() and the bounded identity gate remain authoritative */ })
          }
          throw new ReceptionBackendUnavailable('本机后端暂不可达')
        }
        if (idlePausedSince !== undefined || !sameSession || Date.now() - lastIdentityCheck > 5000) {
          await sessionAuth(false, sameSession)
        }
      } catch (err) {
        if (idleReceptionRecoveryAllowed(err, Date.now(), idlePausedSince, sameSession, running && receptionLease.owns(activation))) {
          idlePausedSince ??= Date.now()
          setStatus('微信接待已暂停 · 正在核实原会话连接')
        }
        throw err
      }
      if (idlePausedSince !== undefined) {
        idlePausedSince = undefined
        idleProbeStarted = false
        setStatus('原接待身份已重新核实 · 恢复监听')
      }
    } catch (err) {
      if (running && idlePausedSince === undefined) stop('接待所属账号已退出或无法核实，请重新开启')
      else if (running && !idleReceptionRecoveryAllowed(err, Date.now(), idlePausedSince, true, receptionLease.owns(activation))) {
        stop('原接待身份已变化或连接恢复超时，请重新开启')
      }
      throw err
    }
  }

  async function callBackendAuthed(method: 'GET' | 'POST', path: string, body: Data, modId: string, timeoutMs = 100_000): Promise<Data> {
    const drainingAck = path === OUTBOX_ACK_PATH
    const auth = await sessionAuth(drainingAck)
    const result = await callBackend(method, path, body, auth.cookie, auth.csrf, modId, timeoutMs, shell,
      drainingAck || path === OUTBOX_PATH ? generation : '')
    if (!drainingAck) await sessionAuth()
    return result
  }

  async function ownerTurn(title: string, text: string, group: boolean, item: Data,
                           consume: () => Promise<void>): Promise<Data | undefined> {
    if (shell !== 'admin' || group || !(await readAllowlist()).includes(title)) return
    const pair = text === '连接管理端'
    const link = ownerLink
    if (!pair && link?.title !== title) return
    const peer = ownerPeer(item)
    const skip = (reason: string) => ({ action: 'skip', reason })
    if (link && (link.title !== title || link.peer !== peer)) return skip('微信账号不匹配，已阻止管理端转交')
    const check = await callBackendAuthed('POST', MODEL_PATH, {
      action: 'owner_check', contact: title, is_group: false,
    }, '', 10000)
    if (check.eligible !== true || link !== ownerLink) return skip('管理端会话或老板配置已变化')
    const auth = await sessionAuth()
    if (pair) {
      await consume()
      const choice = await dialog.showMessageBox({
        type: 'question', title: '本机小X · 微信连接', message: '将「' + title + '」接入当前管理端？',
        detail: peer ? '微信账号 ' + item.verified_peer + '。确认后，该账号后续私信可使用管理端记忆并发起派工，仍遵循审批。停止接待即解绑。请核对账号后确认。'
          : '当前只有屏幕识别。每条消息都必须在本机确认后才能转交管理端。',
        buttons: ['取消', '确认连接'], defaultId: 0, cancelId: 0, noLink: true,
      })
      if (choice.response !== 1 || (await sessionAuth()).sid !== auth.sid) return skip('未确认连接')
      ownerLink = { title, peer, since: Date.now() }
      addLog('微信已连接本机小X管理端 · ' + (peer ? '账号已核对' : '逐条确认'))
      return { action: 'send', reply: '老板，已连接本机小X。管理端可查看完整结果。' }
    }
    if (!link || (peer && !(Number(item.create_time) * 1000 > link.since))) return skip('不转交连接前的消息')
    await consume() // reserve before dispatch; never replay on a timeout or a failed receipt
    if (!peer) {
      const choice = await dialog.showMessageBox({ type: 'question', message: '将以下微信原文提交给管理端小X？',
        detail: text, buttons: ['取消', '提交这条消息'], defaultId: 0, cancelId: 0, noLink: true })
      if (choice.response !== 1) return skip('未确认本条消息')
    }
    if ((await sessionAuth()).sid !== auth.sid || link !== ownerLink) return skip('管理端账号已变化')
    const turn = randomUUID()
    addLog('管理端小X开始处理 turn=' + turn)
    const result = await callBackendAuthed('POST', '/api/ai/chat', ownerChatBody(text, turn), '', 180000)
    const reply = ownerAnswer(result)
    if (!reply || link !== ownerLink) {
      addLog('管理端小X未返回可发送的正文或连接已变更 turn=' + turn)
      return skip('管理端回复未发送，请查看本机小X记录')
    }
    addLog('管理端小X已返回 turn=' + turn)
    return { action: 'send', reply, ownerLink: link, turn }
  }

  async function deliverOwnerAnswer(title: string, decision: Data) {
    const link = ownerLink
    const fail = (error: string) => ({ ok: false, error, detail: '' })
    if (!link || link !== decision.ownerLink || link.title !== title) return fail('绑定已变化')
    const parts = answerParts(String(decision.reply))
    const check = async () => {
      await assertSendOwner()
      if (link !== ownerLink || !(await readAllowlist()).includes(title)) throw new Error('接待绑定已解除')
    }
    try {
      for (const part of parts) {
        await check()
        const sent = await deliverTextAndFiles(title, part, [], true)
        if (!sent.ok) return fail(sent.error)
      }
      const detail = '管理端完整正文已分段发送并核验预览 · ' + parts.length + '段 turn=' + decision.turn
      addLog(detail)
      return { ok: true, detail, error: '' }
    } catch { return fail('管理端正文未确认送达，已停止') }
  }

  async function assertSendOwner() {
    await sessionAuth()
    assertActive()
  }

  async function activeModId(): Promise<string> {
    // A management chat belongs to the host, never to the outer workspace's Mod.
    if (shell === 'admin') return ''
    const source = owner && !owner.isDestroyed() ? owner : admin
    if (!source || source.isDestroyed()) return ''
    try {
      const id = await source.executeJavaScript(
        `(() => {
          try {
            const keys = Object.keys(localStorage)
            const key = keys.find(k => k === 'xcagi_active_extension_mod_id' || k.startsWith('xcagi_active_extension_mod_id:'))
            return key ? String(localStorage.getItem(key) || '').trim() : ''
          } catch { return '' }
        })()`,
        true,
      )
      return typeof id === 'string' ? id : ''
    } catch { return '' }
  }

  async function readCsImConfig(): Promise<CsImConfig> {
    try {
      return parseCsImConfig(JSON.parse(await fs.readFile(join(app.getPath('userData'), 'user-cs-im.json'), 'utf8')))
    } catch { return parseCsImConfig({}) }
  }

  async function readAllowlist(): Promise<string[]> {
    try {
      const parsed = JSON.parse(await fs.readFile(allowFile(), 'utf8'))
      return Array.isArray(parsed) ? parsed.map(String).map(s => s.trim()).filter(Boolean).slice(0, 50) : []
    } catch { return [] }
  }
  async function writeAllowlist(list: string[]): Promise<string[]> {
    const clean = [...new Set(list.map(s => String(s).trim()).filter(Boolean))].slice(0, 50)
    await fs.writeFile(allowFile(), JSON.stringify(clean), 'utf8')
    return clean
  }
  async function readState(): Promise<ProcessedState> {
    try {
      const parsed = JSON.parse(await fs.readFile(stateFile(), 'utf8')) as ProcessedState
      return parsed && parsed.processed && typeof parsed.processed === 'object' ? parsed : { processed: {} }
    } catch { return { processed: {} } }
  }
  async function writeState(state: ProcessedState) {
    const entries = Object.entries(state.processed).sort((a, b) => b[1].ts - a[1].ts).slice(0, 200)
    await fs.writeFile(stateFile(), JSON.stringify({ processed: Object.fromEntries(entries) }), 'utf8')
  }

  async function binary(): Promise<string> {
    if (buildPromise) return buildPromise
    const source = join(__dirname, '../native/wechat-agent.swift')
    const outDir = join(app.getPath('userData'), 'native-bin')
    const dest = join(outDir, 'wechat-agent')
    buildPromise = (async () => {
      mkdirSync(outDir, { recursive: true })
      const srcTime = existsSync(source) ? (await fs.stat(source)).mtimeMs : 0
      const binTime = existsSync(dest) ? (await fs.stat(dest)).mtimeMs : 0
      if (!srcTime) throw new Error('缺少微信原生助手源码，请更新桌面端资源')
      if (!binTime || srcTime > binTime) {
        const tmp = dest + '.tmp'
        await execFileAsync('swiftc', ['-parse-as-library', '-O', source, '-o', tmp], { timeout: 120_000 })
        // 固定签名标识，避免 swiftc 输出到 .tmp 导致二进制标识带 .tmp 并命中 TCC 拒绝记录
        await execFileAsync('codesign', ['--force', '--sign', '-', '--identifier', 'wechat-agent', tmp], { timeout: 15_000 })
        await fs.rename(tmp, dest)
      }
      return dest
    })().finally(() => { buildPromise = undefined })
    return buildPromise
  }

  const stop = (reason?: string) => {
    cancelStart?.()
    running = false
    clearTimeout(loopTimer)
    loopTimer = undefined
    cooldowns.clear()
    lastHandledText.clear()
    lastScanSig = ''
    nextScanAt = 0
    agent.close()
    if (reason) addLog(reason)
    lastStatus = reason ? `微信自动回复已停止（${reason}）` : '微信自动回复已停止'
    releaseIfDrained()
    emit(true)
  }
  admin.once('destroyed', () => stop())
  admin.on('did-start-navigation', (e: Electron.Event & { isMainFrame?: boolean; isSameDocument?: boolean }) => {
    if (e.isMainFrame && !e.isSameDocument) stop('页面已离开')
  })

  async function scanFresh(): Promise<Scan> {
    return await agent.request<Scan>('scan', ['0', '', '430', '845'], 15_000)
  }

  async function readCurrentChat(expected: string, attempts = 4) {
    for (let i = 0; i < attempts; i++) {
      await delay(i === 0 ? 320 : 260)
      const scan = await scanFresh()
      if (!scan.ok) continue
      const paneLeft = findPaneLeft(scan)
      const title = cleanTitle(headerTitle(scan, paneLeft))
      if (titleMatches(expected, title)) return { scan, paneLeft, title }
    }
    return null
  }

  async function openChatSafe(target: string): Promise<{ scan: Scan; paneLeft: number; title: string } | { error: string }> {
    const r = await agent.request<Data>('openChat', [target], 32_000)
    if (!r.ok) return { error: `打开目标会话失败：${String(r.error || '')}` }
    const cur = await readCurrentChat(target, 4)
    if (cur) return cur
    const sc = await scanFresh()
    const nowTitle = sc.ok ? cleanTitle(headerTitle(sc, findPaneLeft(sc))) : ''
    return { error: `未确认打开「${target}」（当前会话「${nowTitle || '未识别'}」），已拦截未发送` }
  }

  async function verifyTextDelivery(reply: string): Promise<{ goneFromInput: boolean; confirmed: boolean; sc: Scan; pl: number; pr: number }> {
    const sc = await scanFresh()
    const pl = findPaneLeft(sc)
    const pr = chatPaneRight(sc, pl)
    const top = scanInputTop(sc)
    const probe = compact(reply).slice(0, 8)
    const inInput = probe.length > 0 && sc.items.some(it => it.y + it.h > top - 4 && compact(it.t).includes(probe))
    const inChatSelf = sc.items.some(it => it.y + it.h < top - 6 && it.x > pl + 40 && it.selfMsg && probe.length >= 2 && compact(it.t).includes(probe))
    const inPreview = probe.length >= 3 && sc.items.some(it => it.x > pl - 335 && it.x < pl - 55 && it.y > 40 && compact(it.t).includes(probe.slice(0, 7)))
    return { goneFromInput: !inInput, confirmed: inChatSelf || inPreview, sc, pl, pr }
  }

  async function verifyFileSent(filePath: string, attempts = 3): Promise<boolean> {
    const base = filePath.split('/').pop() || filePath
    const stem = base.replace(/\.[^.]+$/, '')
    const probe = stem.slice(0, 6)
    if (probe.length < 2) return false
    for (let i = 0; i < attempts; i++) {
      await delay(800)
      const sc = await scanFresh()
      const pl = findPaneLeft(sc)
      const top = scanInputTop(sc)
      const inInput = sc.items.some(it => it.y + it.h > top - 4 && compact(it.t).includes(probe))
      const previewHit = sc.items.some(it => it.x < pl - 50 && it.y > 40 && compact(it.t).includes(probe))
      const chatHit = sc.items.some(it => it.y + it.h < top - 6 && it.x > pl + 40 && compact(it.t).includes(probe))
      if (!inInput && (previewHit || chatHit)) return true
    }
    return false
  }

  async function deliverTextFallback(targetTitle: string, reply: string, files: string[] = [], arm = false): Promise<{ ok: boolean; error: string; detail: string }> {
    await assertSendOwner()
    const cleanFiles = files.map(f => String(f || '').trim()).filter(Boolean).slice(0, 8)
    const text = arm ? reply : String(reply || '').trim().slice(0, 1800)
    if (!text && !cleanFiles.length) return { ok: false, error: '无正文且无附件', detail: '' }
    const st = await agent.request<Data>('status', [], 8000)
    const win = (st.window && typeof st.window === 'object') ? st.window as Data : {}
    const width = Number(win.w || 0)
    const height = Number(win.h || 0)
    if (!width || !height) return { ok: false, error: '无法读取微信窗口尺寸', detail: '' }
    const opened = await agent.request<Data>('openChat', [targetTitle], 32_000)
    if (!opened.ok) return { ok: false, error: `打开目标会话失败：${String(opened.error || '')}`, detail: '' }
    await delay(700)
    const pl = 430
    const pr = Math.min(width - 20, 845)
    const x = Math.round((pl + pr) / 2)
    const y = Math.round(height - 126)
    const notes: string[] = []
    const errs: string[] = []
    let textOk = !text
    if (text) {
      await assertSendOwner()
      const sent = await agent.request<Data>(arm ? 'ownerHeader' : 'sendEnter', [String(x), String(y), text], 30_000)
      if (!sent.ok) errs.push('原生发送失败：' + String(sent.error || ''))
      else { textOk = true; notes.push('文字已发出（本地库兜底通道）') }
    }
    for (const fp of cleanFiles) {
      const name = fp.split('/').pop() || fp
      if (!existsSync(fp)) { errs.push(`文件不存在：${name}`); continue }
      await assertSendOwner()
      const r = await agent.request<Data>('sendFile', [String(x), String(y), String(pl), String(pr), fp], 40_000)
      if (!r.ok) { errs.push(`${name}：${String(r.error || '文件发送调用失败')}`); continue }
      notes.push(`已发文件：${name}`)
    }
    return { ok: textOk && errs.length === 0, error: errs.join('；'), detail: notes.join('；') || '已发送' }
  }

  async function deliverTextAndFiles(targetTitle: string, reply: string, files: string[] = [], strict = false): Promise<{ ok: boolean; error: string; detail: string }> {
    await assertSendOwner()
    const cleanFiles = files.map(f => String(f || '').trim()).filter(Boolean).slice(0, 8)
    const text = strict ? reply : String(reply || '').trim().slice(0, 1800)
    if (!text && !cleanFiles.length) return { ok: false, error: '无正文且无附件', detail: '' }
    if (strict && !screenOkCache) return { ok: false, detail: '', error: '无法核对屏幕会话' }
    if (!screenOkCache) return await deliverTextFallback(targetTitle, text, cleanFiles)

    const first = await scanFresh().catch(() => ({ ok: false, items: [] } as unknown as Scan))
    if (!first.ok || !Array.isArray(first.items) || first.items.length === 0) {
      if (strict) return { ok: false, detail: '', error: '无法核对屏幕会话' }
      return await deliverTextFallback(targetTitle, text, cleanFiles)
    }
    let pl = findPaneLeft(first)
    const nowTitle = cleanTitle(headerTitle(first, pl))
    if (!titleMatches(targetTitle, nowTitle)) {
      const opened = await openChatSafe(targetTitle)
      if ('error' in opened) return { ok: false, error: opened.error, detail: '' }
      pl = opened.paneLeft
    }

    const notes: string[] = []
    const errs: string[] = []
    let textOk = !text
    if (text) {
      const sc = await scanFresh()
      pl = findPaneLeft(sc)
      const pr = chatPaneRight(sc, pl)
      if (strict ? targetTitle !== cleanTitle(headerTitle(sc, pl)) : !titleMatches(targetTitle, cleanTitle(headerTitle(sc, pl)))) {
        return { ok: false, error: '发送文字前会话标题不一致，已拦截', detail: '' }
      }
      const x = Math.round((pl + pr) / 2)
      const y = Math.round(scanInputTop(sc) + 22)
      await assertSendOwner()
      const sent = await agent.request<Data>('send', [String(x), String(y), String(pl), String(pr), text], 30_000)
      if (!sent.ok) {
        errs.push('原生发送失败：' + String(sent.error || ''))
      } else {
        await delay(700)
        let v = await verifyTextDelivery(text)
        if (!v.goneFromInput) {
          await assertSendOwner()
          await agent.request('click', [String(Math.round(v.pr - 40)), String(Math.round(v.sc.height - 45))], 8000)
          await delay(1300)
          v = await verifyTextDelivery(text)
        }
        if (v.goneFromInput && (!strict || v.confirmed)) {
          textOk = true
          notes.push(v.confirmed ? '文字已发出并回读到己方气泡/预览' : '文字已离开输入框')
        } else {
          errs.push('点击发送后文字仍停留在输入框，未发出')
        }
      }
    }

    const sentFileNames: string[] = []
    for (const fp of cleanFiles) {
      const name = fp.split('/').pop() || fp
      if (!existsSync(fp)) { errs.push(`文件不存在：${name}`); continue }
      const sc = await scanFresh()
      pl = findPaneLeft(sc)
      const pr = chatPaneRight(sc, pl)
      if (!titleMatches(targetTitle, cleanTitle(headerTitle(sc, pl)))) {
        const opened = await openChatSafe(targetTitle)
        if ('error' in opened) { errs.push(`${name}：会话不匹配未发`); continue }
      }
      const sc2 = await scanFresh()
      const pl2 = findPaneLeft(sc2)
      const pr2 = chatPaneRight(sc2, pl2)
      const x = Math.round((pl2 + pr2) / 2)
      const y = Math.round(scanInputTop(sc2) + 22)
      await assertSendOwner()
      const r = await agent.request<Data>('sendFile', [String(x), String(y), String(pl2), String(pr2), fp], 40_000)
      if (!r.ok) { errs.push(`${name}：${String(r.error || '文件发送调用失败')}`); continue }
      let okF = await verifyFileSent(fp, 2)
      if (!okF) {
        await assertSendOwner()
        await agent.request('click', [String(Math.round(pr2 - 40)), String(Math.round(sc2.height - 45))], 8000)
        okF = await verifyFileSent(fp, 2)
      }
      if (okF) sentFileNames.push(name)
      else errs.push(`${name}：发送后未在聊天/预览确认到文件`)
    }

    const detail = [...notes, ...(sentFileNames.length ? [`已发文件：${sentFileNames.join('、')}`] : [])].join('；')
    return { ok: textOk && errs.length === 0, error: errs.join('；'), detail: detail || '已发送' }
  }

  async function handleIncoming(title: string, scan: Scan, paneLeft: number, targetKey?: string): Promise<string | null> {
    const incoming = latestIncoming(scan, paneLeft, chatPaneRight(scan, paneLeft))
    if (!incoming) return null
    const state = await readState()
    const fp = `${title}|${compact(incoming.text)}`
    const prev = state.processed[title]
    const now = Date.now()
    if (prev && prev.fp === fp && now - prev.ts < 86_400_000) return null
    const recent = lastHandledText.get(title)
    if (recent && recent.text === incoming.text && now - recent.ts < 300_000) return null
    const backoff = failBackoffs.get(title)
    if (backoff && backoff > now) return null

    const csCfg = await readCsImConfig()
    const isGroup = isGroupChatTitle(scan, paneLeft, title, csCfg)
    setStatus(`收到「${title}」新消息，正在处理…`, `收到「${title}」：${incoming.text.slice(0, 24)}`)
    let decision: Data = {}
    try {
      decision = await ownerTurn(title, incoming.text, isGroup, {}, async () => {
        state.processed[title] = { fp, ts: now }
        await writeState(state)
      }) ?? await callBackendAuthed('POST', MODEL_PATH, {
        action: 'reply', event: randomUUID(), contact: title,
        is_group: isGroup,
        message: incoming.text, history: incoming.history,
      }, await activeModId(), 120_000)
    } catch (error) {
      const msg = error instanceof Error ? error.message : '模型接口异常'
      if (!running) return null
      const tries = (attemptCounts.get(fp) || 0) + 1
      attemptCounts.set(fp, tries)
      failBackoffs.set(title, now + 60_000)
      if (tries >= 2) { state.processed[title] = { fp, ts: now, text: incoming.text }; await writeState(state) }
      addLog(`「${title}」模型处理异常（第${tries}次）：${msg.slice(0, 50)}`)
      return null
    }

    if (decision.action === 'queued') {
      state.processed[title] = { fp, ts: now, text: incoming.text }
      lastHandledText.set(title, { text: incoming.text, ts: now })
      failBackoffs.delete(title)
      await writeState(state)
      if (targetKey && !isGroup) cooldowns.delete(targetKey)
      setStatus(`校园业务员已受理「${title}」，由外发队列发出`, `「${title}」已交校园业务员队列处理`)
      return null
    }

    const reply = String(decision.reply || '').trim()
    if (decision.error || !reply) {
      const tries = (attemptCounts.get(fp) || 0) + 1
      attemptCounts.set(fp, tries)
      if (tries < 2 && decision.error) failBackoffs.set(title, now + 60_000)
      else { state.processed[title] = { fp, ts: now, text: incoming.text }; await writeState(state) }
      addLog(`「${title}」本轮未回复：${String(decision.reason || decision.error || '未生成内容').slice(0, 50)}`)
      return `${title}：${String(decision.reason || '小X未生成回复').slice(0, 36)}`
    }

    const sent = decision.ownerLink ? await deliverOwnerAnswer(title, decision) : await deliverTextAndFiles(title, reply, [])
    state.processed[title] = { fp, ts: now, text: incoming.text }
    await writeState(state)
    lastHandledText.set(title, { text: incoming.text, ts: now })
    if (targetKey && !isGroup) cooldowns.delete(targetKey)
    lastScanSig = ''
    nextScanAt = 0
    if (!sent.ok) {
      addLog(`给「${title}」发送未确认成功：${sent.error}`)
      setStatus(`回复「${title}」发送未成功：${sent.error.slice(0, 30)}`)
      return `回复「${title}」未确认送达`
    }
    if (decision.ownerLink) return '已自动回复管理端正文'
    setStatus(`已自动回复 ${title}：${reply.slice(0, 18)}`, `已发送给 ${title}（已回读校验）：${reply.slice(0, 24)}`)
    return `已自动回复 ${title}：${reply.slice(0, 18)}`
  }

  async function pumpOutbox(direct?: Data) {
    const run = generation, sid = verifiedSid
    const modId = await activeModId()
    const res = await callBackendAuthed('GET', OUTBOX_PATH, direct ?? {}, modId, 25_000)
    const item = (res.item && typeof res.item === 'object') ? res.item as Data : null
    if (!item || !item.id) return null
    const id = String(item.id)
    const target = String(item.target || '')
    const text = String(item.text || '')
    const files = Array.isArray(item.files) ? item.files.map(String).filter(Boolean) : []
    const assertCurrent = async () => {
      if (direct && (item.id !== direct.request_id || item.kind !== 'chat' ||
          item.target !== direct.target || item.text !== (direct.text ?? '') ||
          JSON.stringify(item.files) !== JSON.stringify(direct.files ?? []))) throw new Error('原单不匹配')
      await assertSendOwner()
      if (await activeModId() !== modId || !run || generation !== run || !sid || verifiedSid !== sid) throw new Error('领取会话已变更')
    }
    if (item.kind === 'moment') {
      const visibility = String(item.visibility || 'public') === 'private' ? 'private' : 'public'
      const label = visibility === 'private' ? '仅自己可见' : '公开'
      setStatus(`正在发表朋友圈（${label}）…`, `朋友圈任务出队（文案${text ? '有' : '无'}、图片${files.length}张）`)
      let out = { ok: false, detail: '', error: '' }
      try {
        await assertCurrent()
        const r = await agent.request<Data>('postMoment', [JSON.stringify({ text, images: files, visibility })], 120_000)
        out = r.ok
          ? { ok: true, detail: String(r.detail || '已发表'), error: '' }
          : { ok: false, detail: '', error: String(r.error || '发朋友圈失败') }
      } catch (e) {
        out = { ok: false, detail: '', error: (e instanceof Error ? e.message : '发朋友圈异常').slice(0, 200) }
      }
      await callBackendAuthed('POST', OUTBOX_ACK_PATH, { id, claim_id: item.claim_id, binding: item.binding, order_id: item.order_id, ok: out.ok, detail: out.detail, error: out.error }, modId, 25_000)
      addLog(out.ok ? `朋友圈发表成功（${label}）` : `朋友圈发表未成功：${out.error.slice(0, 50)}`)
      lastOpenCheckAt = Date.now()
      return { ok: out.ok, detail: out.ok ? `已发表朋友圈（${label}）` : `发朋友圈未成功：${out.error.slice(0, 24)}` }
    }
    const sent = await dispatchClaim(item, async () => {
      await assertCurrent()
      return fs.readFile(allowFile())
    }, agent, async body => {
      await assertCurrent()
      return callBackendAuthed('POST', OUTBOX_ACK_PATH, body, modId, 25_000)
    })
    lastOpenCheckAt = Date.now()
    const status = sent ? `已发送给「${target}」，送达和客户确认待核实` : `给「${target}」的发送结果未知，已停止自动重发`
    setStatus(status, status)
    return { ok: sent, detail: status }
  }

  async function pollLocalInbox(allow: string[], csCfg: CsImConfig): Promise<string | null> {
    const contacts = [...new Set([...allow, ...csCfg.wechat_contacts, ...csCfg.wechat_groups].map(s => String(s || '').trim()).filter(Boolean))].slice(0, 50)
    if (!contacts.length) return null
    let res: Data
    try {
      res = await callBackendAuthed('POST', LOCAL_INBOX_PATH, { contacts }, await activeModId(), 25_000)
    } catch (error) {
      return `本地库兜底读取异常：${error instanceof Error ? error.message.slice(0, 60) : ''}`
    }
    if (res.ok === false) return `本地库兜底暂不可用：${String(res.error || '未配置')}`
    const items = Array.isArray(res.items) ? res.items as Data[] : []
    if (!items.length) return null
    const itemsByContact = new Map<string, Data[]>()
    for (const item of items) {
      const title = cleanTitle(String(item.contact || ''))
      if (!title) continue
      const list = itemsByContact.get(title) || []
      list.push(item)
      itemsByContact.set(title, list)
    }
    const state = await readState()
    const now = Date.now()
    for (const [title, list] of itemsByContact) {
      const batch = localInboxBatch(list, state.processed[title]?.ts || 0, now)
      if (!batch) continue
      const raw = batch.raw
      const text = batch.text
      if (!text) continue
      const isGroup = Boolean(raw.is_group)
      if (!csShouldHandleChat(title, isGroup, csCfg, allow)) continue
      const fp = ownerLink?.title === title && raw.local_id
        ? JSON.stringify([title, raw.shard, raw.local_id, raw.create_time]) : `${title}|${compact(text)}`
      const prev = state.processed[title]
      if (prev && prev.fp === fp && now - prev.ts < 86_400_000) continue
      const mt = Number(raw.create_time || 0) * 1000
      if (prev && mt && mt <= prev.ts) continue
      if (!prev && mt && now - mt > 6 * 60 * 60_000) continue
      const recent = lastHandledText.get(title)
      if (ownerLink?.title !== title && recent && recent.text === text && now - recent.ts < 300_000) continue
      const backoff = failBackoffs.get(title)
      if (backoff && backoff > now) continue
      setStatus(`收到「${title}」新消息，正在处理…`, `收到「${title}」（本地库兜底）：${text.slice(0, 24)}`)
      let decision: Data = {}
      try {
        const history = Array.isArray(raw.history) ? raw.history.map(String) : []
        decision = await ownerTurn(title, text, isGroup, raw, async () => {
          state.processed[title] = { fp, ts: now }
          await writeState(state)
        }) ?? await callBackendAuthed('POST', MODEL_PATH, {
          action: 'reply', event: randomUUID(), contact: title,
          is_group: isGroup, message: text, history,
        }, await activeModId(), 120_000)
      } catch (error) {
        if (!running) return null
        const msg = error instanceof Error ? error.message : '模型接口异常'
        const tries = (attemptCounts.get(fp) || 0) + 1
        attemptCounts.set(fp, tries)
        failBackoffs.set(title, now + 60_000)
        addLog(`「${title}」模型处理异常（第${tries}次）：${msg.slice(0, 50)}`)
        return null
      }
      if (decision.action === 'queued') {
        state.processed[title] = { fp, ts: now, text }
        lastHandledText.set(title, { text, ts: now })
        failBackoffs.delete(title)
        await writeState(state)
        setStatus(`校园业务员已受理「${title}」，由外发队列发出`, `「${title}」已交校园业务员队列处理（本地库兜底）`)
        return null
      }
      const reply = String(decision.reply || '').trim()
      if (decision.error || !reply) {
        const tries = (attemptCounts.get(fp) || 0) + 1
        attemptCounts.set(fp, tries)
        failBackoffs.set(title, now + 60_000)
        if (tries >= 2) {
          state.processed[title] = { fp, ts: now, text }
          await writeState(state)
        }
        addLog(`「${title}」本轮未回复：${String(decision.reason || decision.error || '未生成内容').slice(0, 50)}`)
        return `${title}：${String(decision.reason || '小X未生成回复').slice(0, 36)}`
      }
      const sent = decision.ownerLink ? await deliverOwnerAnswer(title, decision) : await deliverTextFallback(title, reply, [])
      state.processed[title] = { fp, ts: now, text }
      lastHandledText.set(title, { text, ts: now })
      await writeState(state)
      if (!sent.ok) {
        addLog(`给「${title}」发送未确认成功：${sent.error}`)
        setStatus(`回复「${title}」发送未成功：${sent.error.slice(0, 30)}`)
        return `回复「${title}」未确认送达`
      }
      if (decision.ownerLink) return '已自动回复管理端正文'
      setStatus(`已自动回复 ${title}：${reply.slice(0, 18)}`, `已发送给 ${title}（本地库兜底通道）：${reply.slice(0, 24)}`)
      return `已自动回复 ${title}：${reply.slice(0, 18)}`
    }
    return null
  }

  let screenOkCache = false
  let screenFallbackUntil = 0

  async function step(): Promise<string> {
    const allow = await readAllowlist()
    const csCfg = await readCsImConfig()
    const hasCsScope = csCfg.enabled && csCfg.auto_reply_enabled && (csCfg.wechat_contacts.length > 0 || csCfg.wechat_groups.length > 0 || csCfg.wechat_dm)
    if (!allow.length && !hasCsScope) {
      return '微信在线 · 请先添加接待名单（好友昵称或群名）'
    }
    await checkIdleIdentity()
    let quick: Watch = { ok: false } as Watch
    if (!ownerLink?.peer && !LOCAL_DB_ONLY && Date.now() >= screenFallbackUntil) {
      quick = await agent.request<Watch>('watch', [], 6000).catch(() => ({ ok: false } as Watch))
      if (!quick.ok || quick.chatTabActive === false) screenFallbackUntil = Date.now() + 300_000
    }
    const nowMs = Date.now()
    const screenUsable = quick.ok && quick.chatTabActive !== false
    screenOkCache = screenUsable
    let note = ''
    if (!screenUsable) {
      try {
        const fallback = await pollLocalInbox(allow, csCfg)
        if (fallback) {
          if (fallback.startsWith('已自动回复')) return fallback
          note = fallback
        }
      } catch (error) {
        const msg = error instanceof Error ? error.message.slice(0, 100) : '本地库兜底异常'
        if (!note) note = `本地库兜底异常：${msg}`
      }
    }

    // Watch the currently open chat too; failures never block other unread chats or outbox delivery.
    if (screenUsable && nowMs - lastOpenCheckAt > 3500) {
      lastOpenCheckAt = nowMs
      const sc = await scanFresh()
      if (sc.ok) {
        const pl = findPaneLeft(sc)
        const title = cleanTitle(headerTitle(sc, pl))
        if (title && csShouldHandleChat(title, isGroupChatTitle(sc, pl, title, csCfg), csCfg, allow)) {
          const result = await handleIncoming(title, sc, pl)
          if (result && result.startsWith('已自动回复')) return result
          if (result) note = result
        }
      }
    }

    if (screenUsable && quick.badges?.length) {
      const sig = quick.badges.map(b => Math.round(b.y)).sort((a, b) => a - b).join(',')
      if (!(sig === lastScanSig && nowMs < nextScanAt)) {
        lastScanSig = sig
        nextScanAt = nowMs + 1500
        const scan = await scanFresh()
        if (scan.ok) {
          const now = Date.now()
          const targets = findUnreadTargets(scan)
            .filter(t => (cooldowns.get(t.key) || 0) < now && csUnreadCandidate(t.name, csCfg, allow))
          if (targets.length) {
            const target = targets[0]
            const groupCandidate = csGroupTargetMatch(target.name, csCfg)
            cooldowns.set(target.key, now + (groupCandidate ? csCfg.group_cooldown_sec * 1000 : 10_000))
            addLog(`${groupCandidate ? '发现客服群未读' : '发现待处理未读'}：${target.name}`)
            await agent.request('click', ['135', String(target.rowY)], 8000)
            const opened = await readCurrentChat(target.name)
            if (opened) {
              const { scan: after, paneLeft, title } = opened
              if (csShouldHandleChat(title || target.name, isGroupChatTitle(after, paneLeft, title || target.name, csCfg), csCfg, allow)) {
                const handled = await handleIncoming(title || target.name, after, paneLeft, target.key)
                if (handled && handled.startsWith('已自动回复')) return handled
                if (handled) note = handled
              } else if (title) {
                note = `跳过非客服负责会话「${title}」`
              }
            }
          }
        }
      }
    }

    if (nowMs - lastOutboxAt > 2000) {
      lastOutboxAt = Date.now()
      try {
        const ob = await pumpOutbox()
        if (ob) return ob.detail
      } catch (error) {
        const msg = error instanceof Error ? error.message.slice(0, 100) : '外发队列异常'
        if (!note) note = `外发队列检查异常：${msg}`
      }
    }

    if (note) return `监听中（${note}）`
    if (!screenUsable) return '微信在线 · 监听中（本地库兜底）'
    if (!quick.badges?.length) {
      lastScanSig = ''
      if (nowMs - lastScrollTopAt > 1600) {
        lastScrollTopAt = nowMs
        await agent.request('scrollTop', [], 8000)
      }
      return '微信在线 · 监听中（暂无新未读）'
    }
    return '微信在线 · 监听中（未读不在接待范围或处理中）'
  }

  async function loopOnce() {
    if (!running || busy) return
    busy = true
    let wait = 250
    try {
      const status = await step()
      if (running) setStatus(status)
    } catch (error) {
      const msg = error instanceof Error ? error.message.slice(0, 160) : '微信自动回复异常'
      if (running && idlePausedSince === undefined) setStatus(`微信监听异常：${msg}`, `异常：${msg}`)
      wait = idlePausedSince !== undefined ? 2000 : 1200
    } finally {
      busy = false
      releaseIfDrained()
      if (running) {
        clearTimeout(loopTimer)
        loopTimer = setTimeout(() => { void loopOnce() }, wait)
      }
    }
  }

  admin.ipc.handle('xcagi:wechat-reception', async (e, raw: unknown): Promise<Data> => {
    if (e.senderFrame !== admin.mainFrame) return { error: '管理窗口已关闭' }
    const data = (raw && typeof raw === 'object' ? raw : {}) as Data
    const action = String(data.action || '')
    try {
      if (action === 'get_allowlist') return { list: await readAllowlist(), logs, status: lastStatus, running }
      if (action === 'set_allowlist') {
        const list = await writeAllowlist(Array.isArray(data.list) ? data.list.map(String) : [])
        addLog(`接待名单更新：${list.join('、') || '空'}`)
        emit()
        return { list }
      }
      if (action === 'status') {
        return { running, status: lastStatus, logs }
      }
      if (action === 'chats' || action === 'groups') {
        await verifiedSession()
        const path = action === 'chats'
          ? '/api/desktop/automation/wechat-chats'
          : '/api/desktop/automation/wechat-groups'
        const body: Data = { limit: Number(data.limit) || 100, q: String(data.q || '') }
        if (action === 'chats') body.include_hidden = data.include_hidden !== false
        return await callBackendAuthed('POST', path, body, await activeModId(), 20_000)
      }
      if (action === 'send_to') {
        if (!running || busy || typeof data.request_id !== 'string' || !/^wxactive-[0-9a-f]{16}$/.test(data.request_id)) {
          return { ok: false, message_sent: false, error: '需要已开启且空闲的接待和原业务单外发编号' }
        }
        busy = true
        try {
          const out = await pumpOutbox(data)
          if (out?.ok) return { ...out, message_sent: true, recipient_received: false, recipient_confirmed: false }
          return { ok: false, message_sent: false, error: out?.detail ?? '原单未领取，勿重复发送' }
        } finally {
          busy = false
          releaseIfDrained()
        }
      }
      if (action === 'post_moment') {
        const visRaw = String(data.visibility || 'public')
        if (visRaw !== 'private' && visRaw !== 'public') return { ok: false, error: 'visibility 仅支持 private 或 public' }
        const text = String(data.text || '')
        const images = Array.isArray(data.images) ? data.images.map(String).filter(Boolean) : []
        if (!text.trim() && !images.length) return { ok: false, error: '朋友圈文案与图片不能同时为空' }
        if (busy || starting || (!running && activation)) return { ok: false, error: '微信接待正在处理其他动作，请稍后重试' }
        // Preserve the original explicit manual action, but never let it run
        // in parallel with another controller's automatic reception.
        const temporary = !running
        if (temporary) activation = receptionLease.claim()
        const token = activation
        let cancelled = false
        if (temporary) cancelStart = () => { cancelled = true }
        busy = true
        try {
          if (temporary) {
            await verifiedSession()
            if (cancelled || activation !== token || !receptionLease.owns(token)) {
              throw new Error('微信操作已经停止')
            }
          } else {
            await assertSendOwner()
          }
          const r = await agent.request<Data>('postMoment', [JSON.stringify({ text, images, visibility: visRaw })], 120_000)
          addLog(r.ok ? `朋友圈发表成功（${visRaw === 'private' ? '私密' : '公开'}）` : `朋友圈发表失败：${String(r.error || '').slice(0, 60)}`)
          return r
        } finally {
          busy = false
          if (temporary) cancelStart = undefined
          releaseIfDrained()
          lastOpenCheckAt = Date.now()
        }
      }
      if (action === 'start') {
        if (running) return { status: lastStatus, running, logs }
        if (busy || starting || activation) return { error: '原接待正在停止或初始化，请稍后重试' }
        activation = receptionLease.claim()
        generation = randomUUID()
        const startToken = activation
        starting = true
        // stop() marks a pending start as canceled without releasing until it drains.
        let cancelled = false
        const onCancel = () => { cancelled = true }
        cancelStart = onCancel
        try {
        const auth = await verifiedSession()
        if (!(await readAllowlist()).length) return { error: '请先添加微信接待名单（好友昵称或群名）' }
        await binary()
        const st = await agent.request<Data>('status', [], 8000)
        if (!st.screenPreflight) {
          try { await agent.request<Data>('request', [], 4000) } catch { /* 无屏幕录制权限时走本地库兜底 */ }
        }
        if (!st.axTrusted) return { error: '请在系统设置「隐私与安全性 → 辅助功能」中允许本机小X后重试' }
        if (!st.running || !st.window) return { error: '请先登录微信并保持主窗口可见（勿最小化）' }
        if (!running) {
          const finalAuth = await verifiedSession()
          if (cancelled || activation !== startToken || !receptionLease.owns(startToken)) throw new Error('微信接待启动已停止')
          if (!sameReceptionOwner(auth.identity, finalAuth.identity)) throw new Error('微信接待账号已变化，请重试')
          boundOwner = finalAuth.identity
          verifiedSid = finalAuth.sid
          lastIdentityCheck = Date.now()
          running = true
          lastScanSig = ''
          nextScanAt = 0
          cooldowns.clear()
          addLog(st.screenPreflight ? '启动微信自动回复' : '启动微信自动回复（屏幕录制未授权，已切换本地库兜底）')
          setStatus(st.screenPreflight ? '微信在线 · 监听中' : '微信在线 · 监听中（本地库兜底）', '微信自动回复已开启')
          clearTimeout(loopTimer)
          loopTimer = setTimeout(() => { void loopOnce() }, 0)
        }
        return { status: lastStatus, running, logs }
        } finally {
          starting = false
          cancelStart = undefined
          releaseIfDrained()
        }
      }
      if (action === 'stop') {
        stop()
        return { running: false, status: lastStatus, logs }
      }
      return { error: '未知微信接待指令' }
    } catch (error) {
      const msg = error instanceof Error ? error.message.slice(0, 180) : '微信自动回复异常'
      addLog(`操作失败：${msg}`)
      emit()
      return { error: msg }
    }
  })
}
