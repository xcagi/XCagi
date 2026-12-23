import { app, type WebContents } from 'electron'
import { execFile } from 'node:child_process'
import { existsSync, mkdirSync, promises as fs } from 'node:fs'
import { dirname, join } from 'node:path'
import { promisify } from 'node:util'
import { randomUUID } from 'node:crypto'

type Data = Record<string, unknown>
type Item = { t: string; x: number; y: number; w: number; h: number; selfMsg?: boolean }
type Badge = { x: number; y: number; count: number }
type Scan = { ok: boolean; error?: string; width: number; height: number; items: Item[]; badges: Badge[] }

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

export function findPaneLeft(scan: { width: number; items: Item[] }): number {
  const heads = scan.items
    .filter(it => it.y >= 6 && it.y <= 38 && it.x >= 190 && it.h >= 14 && it.w >= 16 && !/^[Q…•·×\s]+$/.test(it.t))
    .sort((a, b) => a.x - b.x)
  if (heads.length) return Math.max(170, Math.round(heads[0].x - 13))
  return Math.min(Math.round(scan.width * 0.32), 205)
}

export function headerTitle(scan: Scan, paneLeft: number): string {
  const items = scan.items
    .filter(it => it.x >= paneLeft && it.y < 42 && it.h >= 13 && it.w >= 18 && !/^[Q…•·×\s]+$/.test(it.t))
    .sort((a, b) => a.x - b.x)
  return (items[0]?.t || '').trim()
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

export function latestIncoming(scan: Scan, paneLeft: number): { text: string; history: string[] } | null {
  const items = scan.items
    .filter(it => it.x > paneLeft + 25 && it.y > 48 && it.y < scan.height - 86 && !isNoise(it.t))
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

export function wechatReception(admin: WebContents, live: () => boolean, recover: () => Promise<void>) {
  let running = false
  let pending: { id: string; title: string } | undefined
  let buildPromise: Promise<string> | undefined
  const cooldowns = new Map<string, number>()
  const lastIncomingAt = new Map<string, { text: string; ts: number }>()
  const stop = () => {
    running = false
    pending = undefined
    cooldowns.clear()
    lastIncomingAt.clear()
  }
  admin.once('destroyed', stop)
  admin.on('did-start-navigation', (e: Electron.Event & { isMainFrame?: boolean; isSameDocument?: boolean }) => {
    if (e.isMainFrame && !e.isSameDocument) stop()
  })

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

  async function run<T extends Data>(args: string[], timeoutMs = 40_000): Promise<T> {
    const bin = await binary()
    const { stdout } = await execFileAsync(bin, args, { timeout: timeoutMs, maxBuffer: 16 * 1024 * 1024 })
    const line = stdout.trim().split('\n').pop() || '{}'
    return JSON.parse(line) as T
  }

  function parseGroups(raw: unknown): string[] {
    let list: unknown[] = []
    if (Array.isArray(raw)) list = raw
    else if (typeof raw === 'string' && raw.trim()) {
      try { const parsed = JSON.parse(raw); if (Array.isArray(parsed)) list = parsed } catch { list = raw.split(/[,，、\n]/) }
    }
    return list.map(g => String(g).trim()).filter(Boolean).slice(0, 50)
  }

  admin.ipc.handle('xcagi:wechat-reception', async (e, raw: unknown): Promise<Data> => {
    if (e.senderFrame !== admin.mainFrame) return { error: '管理窗口已关闭' }
    const data = (raw && typeof raw === 'object' ? raw : {}) as Data
    const action = String(data.action || '')
    if (action === 'stop') { stop(); return {} }
    try {
      if (action === 'status') {
        await binary()
        const st = await run<Data>(['status'])
        return st
      }
      if (action === 'start') {
        await binary()
        let st = await run<Data>(['status'])
        if (!st.screenPreflight) await run<Data>(['request'])
        if (!st.screenPreflight) return { error: '请在系统设置「隐私与安全性 → 屏幕录制」中允许本机小X后重试' }
        if (!st.axTrusted) return { error: '请在系统设置「隐私与安全性 → 辅助功能」中允许本机小X后重试' }
        if (!st.running || !st.window) return { error: '请先登录微信并保持主窗口可见（勿最小化）' }
        pending = undefined
        running = true
        return { status: '微信自动回复已开启' }
      }
      if (action === 'observe') {
        if (!running) return { status: '微信自动回复未开启' }
        if (!live()) { if (recover) await recover() }
        const scan = await run<Scan>(['scan'])
        if (!scan.ok) return { status: '无法读取微信窗口：' + (scan.error || '请保持微信主窗口可见') }
        const groups = parseGroups(data.groups)
        const now = Date.now()
        const targets = findUnreadTargets(scan).filter(t => (cooldowns.get(t.key) || 0) < now)
        if (!targets.length) return { status: '微信在线 · 监听中（暂无新未读）' }
        const target = targets[0]
        cooldowns.set(target.key, now + 90_000)
        await run(['click', '135', String(target.rowY)])
        await delay(950)
        const after = await run<Scan>(['scan'])
        if (!after.ok) return { status: '打开会话后无法读取画面，已跳过' }
        const paneLeft = findPaneLeft(after)
        const title = cleanTitle(headerTitle(after, paneLeft) || target.name)
        if (!title) return { status: '未能识别会话名称，已跳过' }
        const decision = groupDecision(title, groups)
        if (decision.looksGroup && !decision.listed) return { status: `已忽略非指定群：${title}` }
        const incoming = latestIncoming(after, paneLeft)
        if (!incoming) return { status: `${title}：最后一条为己方消息或无文字内容，跳过` }
        const prev = lastIncomingAt.get(title)
        if (prev && prev.text === incoming.text && now - prev.ts < 120_000) return { status: `${title}：相同内容刚处理过，避免重复回复` }
        lastIncomingAt.set(title, { text: incoming.text, ts: now })
        const id = randomUUID()
        pending = { id, title }
        return {
          action: 'reply', event: id, contact: title, is_group: decision.listed,
          message: incoming.text, history: incoming.history, status: `收到「${title}」新消息，小X正在生成回复…`,
        }
      }
      if (action === 'commit') {
        if (!running) return { error: '微信自动回复已停止' }
        if (!pending || pending.id !== String(data.event || '')) return { error: '本次回复已失效，未发送' }
        const targetTitle = pending.title
        const reply = String(data.reply || '').trim().slice(0, 480)
        if (!reply) { pending = undefined; return { error: '回复内容为空，未发送' } }
        // Consume before sending so a failure can never be retried blindly.
        pending = undefined
        const current = await run<Scan>(['scan'])
        if (!current.ok) return { error: '发送前无法读取微信画面，未发送' }
        const paneLeft = findPaneLeft(current)
        const nowTitle = cleanTitle(headerTitle(current, paneLeft))
        if (nowTitle !== targetTitle) return { error: `当前会话为「${nowTitle || '未识别'}」，与目标「${targetTitle}」不一致，已拦截未发送` }
        const x = Math.round(paneLeft + (current.width - paneLeft) * 0.4)
        const y = Math.round(current.height - 32)
        const sent = await run<Data>(['send', String(x), String(y), reply])
        if (!sent.ok) return { error: '发送模拟操作失败：' + String(sent.error || '') }
        return { action: 'receipt', status: `已自动回复 ${targetTitle}：${reply.slice(0, 18)}` }
      }
      return { error: '未知微信接待指令' }
    } catch (error) {
      return { error: error instanceof Error ? error.message.slice(0, 180) : '微信自动回复异常' }
    }
  })
}
