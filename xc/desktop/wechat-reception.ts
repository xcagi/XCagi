import { app, type WebContents } from 'electron'
import { execFile, spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { existsSync, mkdirSync, promises as fs } from 'node:fs'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { randomUUID } from 'node:crypto'

type Data = Record<string, unknown>
type Item = { t: string; x: number; y: number; w: number; h: number; selfMsg?: boolean }
type Badge = { x: number; y: number; count: number }
type Scan = { ok: boolean; error?: string; width: number; height: number; items: Item[]; badges?: Badge[] }
type Watch = { ok: boolean; error?: string; width: number; height: number; badges?: Badge[] }

const execFileAsync = promisify(execFile)
const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

function cleanTitle(title: string): string {
  return title.trim().replace(/\s*\(\d{1,3}\)\s*$/, '').trim()
}
function stripDots(text: string): string {
  return text.replace(/(\.\.\.|…)+\s*$/, '').trim()
}
function isNoise(t: string): boolean {
  return /^\d{1,2}:\d{2}$/.test(t) || /^\d{1,2}月\d{1,2}日/.test(t) || /^星期[一二三四五六日]/.test(t)
    || t === '发送' || t === 'Q' || /^[•…·×\s]+$/.test(t) || /撤回了一条消息|已撤回/.test(t)
    || /^通话时长/.test(t) || /^\[.*\]$/.test(t)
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

export function latestIncoming(scan: Scan, paneLeft: number, paneRight = scan.width): { text: string; history: string[] } | null {
  const items = scan.items
    .filter(it => it.x > paneLeft + 25 && it.x < paneRight && it.y > 48 && it.y < scan.height - 86 && !isNoise(it.t))
    .sort((a, b) => a.y - b.y || a.x - b.x)
  const lines: { self: boolean; text: string; top: number; bottom: number; x: number }[] = []
  for (const it of items) {
    const p = lines[lines.length - 1]
    const gap = p ? it.y - p.bottom : 999
    if (p && p.self === !!it.selfMsg && Math.abs(it.x - p.x) < 14 && gap <= 13) {
      p.text += ' ' + it.t
      p.bottom = it.y + it.h
    } else {
      lines.push({ self: !!it.selfMsg, text: it.t, top: it.y, bottom: it.y + it.h, x: it.x })
    }
  }
  if (!lines.length) return null
  const bottom = lines[lines.length - 1]
  if (bottom.self) return null
  const last = bottom.text.trim()
  if (!last || /^\[.*\]$/.test(last)) return null
  return { text: last.slice(0, 600), history: lines.slice(-8).map(l => `${l.self ? '我' : '对方'}：${l.text}`) }
}

export function groupDecision(title: string, groups: string[]): { listed: boolean; looksGroup: boolean } {
  const clean = cleanTitle(title)
  const base = stripDots(clean)
  const listed = groups.some(g => {
    const ng = g.trim()
    if (!ng) return false
    return clean === ng || base === stripDots(ng) || clean.startsWith(ng) || (ng.length >= 2 && base.startsWith(stripDots(ng)))
  })
  const looksGroup = listed || /[（(]\d{1,3}[）)]\s*$/.test(title.trim()) || /群聊|交流群|工作群|同学群/.test(clean)
  return { listed, looksGroup }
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

export function wechatReception(admin: WebContents, live: () => boolean, recover: () => Promise<void>) {
  let running = false
  let pending: { id: string; title: string; key: string } | undefined
  let buildPromise: Promise<string> | undefined
  let lastScanSig = ''
  let nextScanAt = 0
  const cooldowns = new Map<string, number>()
  const lastIncomingAt = new Map<string, { text: string; ts: number }>()
  const agent = new AgentClient(binary)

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
        await fs.rename(tmp, dest)
      }
      return dest
    })().finally(() => { buildPromise = undefined })
    return buildPromise
  }

  const stop = () => {
    running = false
    pending = undefined
    cooldowns.clear()
    lastIncomingAt.clear()
    lastScanSig = ''
    nextScanAt = 0
    agent.close()
  }
  admin.once('destroyed', stop)
  admin.on('did-start-navigation', (e: Electron.Event & { isMainFrame?: boolean; isSameDocument?: boolean }) => {
    if (e.isMainFrame && !e.isSameDocument) stop()
  })

  const allowFile = () => join(app.getPath('userData'), 'wechat-allowlist.json')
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

  function parseGroups(raw: unknown): string[] {
    let list: unknown[] = []
    if (Array.isArray(raw)) list = raw
    else if (typeof raw === 'string' && raw.trim()) {
      try { const parsed = JSON.parse(raw); if (Array.isArray(parsed)) list = parsed } catch { list = raw.split(/[,，、\n]/) }
    }
    return list.map(g => String(g).trim()).filter(Boolean).slice(0, 50)
  }

  async function readCurrentChat(expected: string, attempts = 3) {
    for (let i = 0; i < attempts; i++) {
      await delay(i === 0 ? 320 : 240)
      const scan = await agent.request<Scan>('scan', [], 15_000)
      if (!scan.ok) continue
      const paneLeft = findPaneLeft(scan)
      const title = cleanTitle(headerTitle(scan, paneLeft))
      if (titleMatches(expected, title)) return { scan, paneLeft, title }
    }
    return null
  }

  admin.ipc.handle('xcagi:wechat-reception', async (e, raw: unknown): Promise<Data> => {
    if (e.senderFrame !== admin.mainFrame) return { error: '管理窗口已关闭' }
    const data = (raw && typeof raw === 'object' ? raw : {}) as Data
    const action = String(data.action || '')
    if (action === 'stop') { stop(); return {} }
    try {
      if (action === 'get_allowlist') return { list: await readAllowlist() }
      if (action === 'set_allowlist') return { list: await writeAllowlist(Array.isArray(data.list) ? data.list.map(String) : []) }
      if (action === 'status') {
        await binary()
        return await agent.request<Data>('status', [], 8000)
      }
      if (action === 'start') {
        if (!(await readAllowlist()).length) return { error: '请先添加微信接待名单（好友昵称或群名）' }
        await binary()
        let st = await agent.request<Data>('status', [], 8000)
        if (!st.screenPreflight) await agent.request<Data>('request', [], 8000)
        if (!st.screenPreflight) return { error: '请在系统设置「隐私与安全性 → 屏幕录制」中允许本机小X后重试' }
        if (!st.axTrusted) return { error: '请在系统设置「隐私与安全性 → 辅助功能」中允许本机小X后重试' }
        if (!st.running || !st.window) return { error: '请先登录微信并保持主窗口可见（勿最小化）' }
        pending = undefined
        running = true
        return { status: '微信自动回复已开启' }
      }
      if (action === 'observe') {
        if (!running) return { status: '微信自动回复未开启' }
        const allow = await readAllowlist()
        if (!allow.length) return { status: '微信在线 · 请先添加接待名单（好友昵称或群名）' }
        if (!live() && recover) await recover()
        // Fast path: only scan the left strip pixels for unread badges; full OCR runs only when a badge exists.
        const quick = await agent.request<Watch>('watch', [], 8000)
        if (!quick.ok) return { status: '无法读取微信窗口：' + (quick.error || '请保持微信主窗口可见') }
        if (!quick.badges?.length) { lastScanSig = ''; return { status: '微信在线 · 监听中（暂无新未读）' } }
        const sig = quick.badges.map(b => Math.round(b.y)).sort((a, b) => a - b).join(',')
        const nowMs = Date.now()
        // Same unread set and still cooling down / not allowlisted: skip repeated full OCR.
        if (sig === lastScanSig && nowMs < nextScanAt) return { status: '微信在线 · 监听中（未读处理中）' }
        lastScanSig = sig
        nextScanAt = nowMs + 1500
        const scan = await agent.request<Scan>('scan', [], 15_000)
        if (!scan.ok) return { status: '无法读取微信窗口：' + (scan.error || '请保持微信主窗口可见') }
        const now = Date.now()
        const allTargets = findUnreadTargets(scan).filter(t => (cooldowns.get(t.key) || 0) < now)
        const targets = allTargets.filter(t => allowMatch(t.name, allow))
        if (!targets.length) return { status: '微信在线 · 监听中（未读不在接待名单或处理中）' }
        const target = targets[0]
        cooldowns.set(target.key, now + 10_000)
        await agent.request('click', ['135', String(target.rowY)], 8000)
        const opened = await readCurrentChat(target.name)
        if (!opened) return { status: `点击「${target.name}」后未切换到目标会话，已跳过` }
        const { scan: after, paneLeft, title } = opened
        if (!allowMatch(title, allow) && !allowMatch(target.name, allow)) return { status: `已忽略非名单会话：${title}` }
        const decision = { listed: true, looksGroup: /[（(]\d{1,3}[）)]\s*$/.test(title.trim()) || /群聊|交流群|工作群|同学群/.test(cleanTitle(title)) }
        const incoming = latestIncoming(after, paneLeft, chatPaneRight(after, paneLeft))
        if (!incoming) return { status: `${title}：最后一条为己方消息或无文字内容，跳过` }
        const prev = lastIncomingAt.get(title)
        if (prev && prev.text === incoming.text && now - prev.ts < 120_000) return { status: `${title}：相同内容刚处理过，避免重复回复` }
        lastIncomingAt.set(title, { text: incoming.text, ts: now })
        const id = randomUUID()
        pending = { id, title, key: target.key }
        return {
          action: 'reply', event: id, contact: title, is_group: decision.listed,
          message: incoming.text, history: incoming.history, status: `收到「${title}」新消息，小X正在生成回复…`,
        }
      }
      if (action === 'commit') {
        if (!running) return { error: '微信自动回复已停止' }
        if (!pending || pending.id !== String(data.event || '')) return { error: '本次回复已失效，未发送' }
        const targetTitle = pending.title
        const pendingKey = pending.key
        const reply = String(data.reply || '').trim().slice(0, 480)
        if (!reply) { pending = undefined; return { error: '回复内容为空，未发送' } }
        // Consume before sending so a failure can never be retried blindly.
        pending = undefined
        const current = await agent.request<Scan>('scan', [], 15_000)
        if (!current.ok) return { error: '发送前无法读取微信画面，未发送' }
        const paneLeft = findPaneLeft(current)
        const nowTitle = cleanTitle(headerTitle(current, paneLeft))
        if (!titleMatches(targetTitle, nowTitle)) return { error: `当前会话为「${nowTitle || '未识别'}」，与目标「${targetTitle}」不一致，已拦截未发送` }
        const paneRight = chatPaneRight(current, paneLeft)
        const x = Math.round(paneLeft + (paneRight - paneLeft) * 0.45)
        const y = Math.round(current.height - 32)
        const sent = await agent.request<Data>('send', [String(x), String(y), reply], 12_000)
        if (!sent.ok) return { error: '发送模拟操作失败：' + String(sent.error || '') }
        // Reply succeeded: clear the short cooldown so the next incoming message is handled immediately.
        cooldowns.delete(pendingKey)
        lastScanSig = ''
        nextScanAt = 0
        return { action: 'receipt', status: `已自动回复 ${targetTitle}：${reply.slice(0, 18)}` }
      }
      return { error: '未知微信接待指令' }
    } catch (error) {
      return { error: error instanceof Error ? error.message.slice(0, 180) : '微信自动回复异常' }
    }
  })
}
