import { BrowserWindow, app, dialog, net, session } from 'electron'
import { comments } from './reception-comments'
import { follow, inspectFollow } from './douyin-follow'
import { createHash, createHmac, randomUUID, timingSafeEqual } from 'node:crypto'
import { request as httpRequest } from 'node:http'
import { promises as fs } from 'node:fs'
import { join } from 'node:path'
import { desktopWorkspaceToken } from './backend-env'
import { DEFAULT_PORT } from './desktop-config'
import { hasVerifiedDesktopBackend } from './runtime-state'
import { waitForBackendPing } from './backend-process'

type Data = Record<string, string>
const origin = 'https://www.douyin.com'
const hash = (data: string) => createHash('sha256').update(data).digest('hex')
const MEDIA_HOST = /\.(douyinpic|douyinvod|douyin|bytecdn)\.com$/
const MEDIA_MAX_BYTES = 12 * 1024 * 1024
const MEDIA_MAX_CHARS = 24 * 1024 * 1024

function sniffMediaMime(kind: 'image' | 'video', mime: string, bytes: Buffer): string {
  if (kind === 'image') {
    if (['image/jpeg', 'image/png', 'image/webp', 'image/gif'].includes(mime)) return mime
    if (bytes[0] === 0xff && bytes[1] === 0xd8) return 'image/jpeg'
    if (bytes.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) return 'image/png'
    if (bytes.subarray(0, 4).toString() === 'RIFF' && bytes.subarray(8, 12).toString() === 'WEBP') return 'image/webp'
    if (bytes.subarray(0, 3).toString() === 'GIF') return 'image/gif'
    throw Error('image type')
  }
  if (['video/mp4', 'video/webm', 'video/quicktime'].includes(mime)) return mime
  if (bytes.length >= 12 && bytes.subarray(4, 8).toString() === 'ftyp') {
    return bytes.subarray(8, 12).toString().startsWith('qt') ? 'video/quicktime' : 'video/mp4'
  }
  if (bytes[0] === 0x1a && bytes[1] === 0x45 && bytes[2] === 0xdf && bytes[3] === 0xa3) return 'video/webm'
  throw Error('video type')
}

function fetchMediaBytes(ses: Electron.Session, raw: string): Promise<{ mime: string; bytes: Buffer }> {
  return new Promise((resolve, reject) => {
    let url: URL
    try {
      url = new URL(raw)
    } catch {
      reject(Error('url'))
      return
    }
    if (url.protocol !== 'https:' || (url.origin !== origin && !MEDIA_HOST.test(url.hostname))) {
      reject(Error('host'))
      return
    }
    const req = net.request({
      url: url.toString(), method: 'GET', session: ses, credentials: 'include', redirect: 'follow',
      headers: { Referer: origin + '/', Accept: 'image/avif,image/webp,image/*,video/*,*/*;q=0.8' },
    })
    const chunks: Buffer[] = []
    let total = 0
    let settled = false
    const fail = (error: Error) => {
      if (settled) return
      settled = true
      req.abort()
      reject(error)
    }
    req.on('response', response => {
      if (response.statusCode !== 200) {
        fail(Error('status'))
        return
      }
      const mime = String(response.headers['content-type'] || '').split(';')[0].trim().toLowerCase()
      response.on('data', (chunk: Buffer) => {
        total += chunk.length
        if (total > MEDIA_MAX_BYTES) {
          fail(Error('size'))
          return
        }
        chunks.push(chunk)
      })
      response.on('end', () => {
        if (settled) return
        settled = true
        resolve({ mime, bytes: Buffer.concat(chunks) })
      })
      response.on('error', () => fail(Error('response')))
    })
    req.on('error', () => fail(Error('request')))
    req.on('abort', () => fail(Error('aborted')))
    req.end()
  })
}

function inlineMediaData(kind: 'image' | 'video', raw: string): string {
  const match = /^data:([^;,]+);base64,([A-Za-z0-9+/=]+)$/.exec(raw)
  if (!match) throw Error('inline')
  const bytes = Buffer.from(match[2], 'base64')
  if (bytes.length > MEDIA_MAX_BYTES) throw Error('size')
  return `data:${sniffMediaMime(kind, match[1].toLowerCase(), bytes)};base64,${match[2]}`
}

// Read-only bridge: React fiber props exist only in the main world. Stamp stable IDs onto DOM attributes.
function stampCommentFiber() {
  const out = { notices: 0, comments: 0 }
  const propsChain = (el: Element, depth: number) => {
    const key = Object.keys(el).find(k => k.startsWith('__reactFiber$'))
    let f = key ? (el as unknown as Record<string, { memoizedProps?: Record<string, unknown>, return?: unknown } | null>)[key] : null
    const res: Record<string, unknown>[] = []
    for (let d = 0; f && d < depth; d++, f = (f.return as typeof f) || null) {
      if (f.memoizedProps && typeof f.memoizedProps === 'object') res.push(f.memoizedProps)
    }
    return res
  }
  for (const el of Array.from(document.querySelectorAll<HTMLElement>('div,li'))) {
    if (!el.getClientRects().length) continue
    for (const mp of propsChain(el, 5)) {
      const rawId = mp.noticeId
      const ni = mp.noticeInfo as { comment?: { cid?: unknown }, schema_url?: unknown } | undefined
      const nid = typeof rawId === 'string' && /^\d{15,25}$/.test(rawId) ? rawId : ''
      if (!nid && !ni) continue
      if (nid) el.setAttribute('data-xc-nid', nid)
      else el.removeAttribute('data-xc-nid')
      if (ni?.comment?.cid) el.setAttribute('data-xc-cid', String(ni.comment.cid))
      else el.removeAttribute('data-xc-cid')
      const mentionCid = ni?.comment?.cid ? String(ni.comment.cid)
        : String(ni?.schema_url || '').match(/[?&]cid=(\d{15,25})/)?.[1] || ''
      if (mentionCid) el.setAttribute('data-xc-mcid', mentionCid)
      else el.removeAttribute('data-xc-mcid')
      out.notices++
      break
    }
  }
  for (const el of Array.from(document.querySelectorAll<HTMLElement>('[data-e2e="comment-item"]'))) {
    if (!el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') continue
    for (const mp of propsChain(el, 6)) {
      const c = mp.commentInfo as { cid?: unknown, text?: unknown, replyId?: unknown, replyToUserId?: unknown, user?: { nickname?: unknown } } | undefined
      if (!c || !c.cid || typeof c.text !== 'string') continue
      el.setAttribute('data-xc-cid', String(c.cid))
      el.setAttribute('data-xc-text', encodeURIComponent(c.text))
      el.setAttribute('data-xc-rid', String(c.replyId || '0'))
      el.setAttribute('data-xc-toid', String(c.replyToUserId || '0'))
      if (c.user?.nickname) el.setAttribute('data-xc-nick', String(c.user.nickname))
      out.comments++
      break
    }
  }
  return out
}

function clickPagePoint(win: BrowserWindow, x: number, y: number) {
  if (win.isDestroyed() || !Number.isFinite(x) || !Number.isFinite(y)) return
  const wc = win.webContents
  wc.sendInputEvent({ type:'mouseMove', x, y })
  wc.sendInputEvent({ type:'mouseDown', button:'left', clickCount:1, x, y })
  wc.sendInputEvent({ type:'mouseUp', button:'left', clickCount:1, x, y })
}

// Read-only list of the account's recent 1-on-1 DM conversations from the rendered drawer.
function fanConversationList() {
  const items = Array.from(document.querySelectorAll('[data-e2e="conversation-item"]')).filter(e => e.getClientRects().length)
  const text = (e: Element | null) => ((e as HTMLElement | null)?.innerText || '').replace(/\s+/g, ' ').trim()
  return items.slice(0, 20).map(el => {
    const fk = Object.keys(el).find(k => k.startsWith('__reactFiber$'))
    let conv: Record<string, unknown> | undefined
    const seen = new Set<object>()
    const find = (o: unknown, d: number) => {
      if (!o || typeof o !== 'object' || d > 8 || seen.has(o) || conv) return
      if (o instanceof Element || o instanceof Window || o instanceof Document) return
      seen.add(o)
      const c = (o as { conversation?: Record<string, unknown> }).conversation
      if (c && typeof c === 'object' && c.toParticipantSecUserId) { conv = c; return }
      for (const k of Object.keys(o as object)) {
        if (k === 'return' || k === 'child' || k === 'sibling' || k === 'stateNode' || k === '_owner') continue
        try { find((o as Record<string, unknown>)[k], d + 1) } catch { /* ignore */ }
      }
    }
    if (fk) find((el as unknown as Record<string, unknown>)[fk], 0)
    const slug = conv && typeof conv.toParticipantSecUserId === 'string' ? conv.toParticipantSecUserId : ''
    const sortOrder = (conv && Number(conv.sortOrder)) || 0
    const bizType = conv ? String(conv.bizType || '1') : '1'
    const badge = el.querySelector('[class*="im-saas-unreadCountBadge"]:not([class*="mutedUnreadBadge"])')
    return {
      slug, sortOrder, bizType, unread: text(badge),
      title: text(el.querySelector('.conversationConversationItemtitle')), preview: text(el).slice(0, 160),
    }
  })
}

// Runs in isolated world 1001 after opening a comment's work modal. Seeks three timestamps
// and draws real video frames without cross-origin canvas tainting issues.
async function commentVideoFrames() {
  const visible = (e: HTMLElement) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden'
  const descEl = Array.from(document.querySelectorAll<HTMLElement>('[data-e2e="video-desc"]')).find(visible)
  const desc = (descEl?.innerText || '').replace(/展开\s*$/, '').trim().slice(0, 700)
  const videos = Array.from(document.querySelectorAll('video')).filter(visible)
    .sort((a, b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)
  const v = videos[0]
  if (v && Number.isFinite(v.duration) && v.duration > 0) {
    v.pause()
    const dur = v.duration
    const ratios = dur >= 20 ? [0.15, 0.45, 0.75] : [0.1, 0.5, 0.85]
    const frames: string[] = []
    for (const r of ratios) {
      await new Promise<void>(resolve => {
        let done = false
        const finish = () => { if (done) return; done = true; v.removeEventListener('seeked', finish); resolve() }
        v.addEventListener('seeked', finish)
        setTimeout(finish, 1500)
        try { v.currentTime = Math.max(0, Math.min(dur - 0.2, dur * r)) } catch { finish() }
      })
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      try {
        const c = document.createElement('canvas')
        const vw = v.videoWidth || 360, vh = v.videoHeight || 640
        const scale = Math.min(1, 360 / vw)
        c.width = Math.max(1, Math.round(vw * scale))
        c.height = Math.max(1, Math.round(vh * scale))
        c.getContext('2d')?.drawImage(v, 0, 0, c.width, c.height)
        const url = c.toDataURL('image/jpeg', 0.6)
        if (url.startsWith('data:image/jpeg;base64,') && url.length < 500000) frames.push(url)
      } catch { /* skip unreadable frame */ }
    }
    return { frames, desc }
  }
  const imgs = Array.from(document.querySelectorAll('img'))
    .filter(e => visible(e) && e.naturalWidth >= 200 && e.getBoundingClientRect().left < 880 && !e.closest('a[href*="/user/"]'))
    .map(e => e.currentSrc || e.src)
    .filter(s => s.startsWith('https://') && /\.(douyinpic|douyin|bytecdn)\.com$/.test(new URL(s).hostname))
  return { frames: [], imageUrls: Array.from(new Set(imgs)).slice(0, 3), desc }
}

// Arm in the same isolated-world task as the read, so arrivals between IPC calls are retained.
// A mutation is only a wakeup. Identity, content and send permission always come from a fresh read.
export function arm(root: HTMLElement, profile?: string, fallback = 3000) {
  const world = window as Window & { wake?: Promise<number>; cancel?: () => void }
  world.cancel?.()
  world.wake = new Promise(resolve => {
    const finish = (at = 0) => { observer.disconnect(); clearTimeout(timer); resolve(at) }
    const observer = new MutationObserver(changes => {
      if (!profile || changes.some(change => {
        const selector = 'a[href*="/user/' + profile + '"]'
        const el = change.target instanceof Element ? change.target : change.target.parentElement
        return el?.closest(selector) || Array.from(change.addedNodes).some(node =>
          node instanceof Element && (node.matches(selector) || node.querySelector(selector)))
      })) finish(Date.now())
    })
    const timer = setTimeout(finish, fallback)
    world.cancel = finish
    observer.observe(root, {childList:true, subtree:true, characterData:true, attributeFilter:['href']})
  })
}

// Runs in Chromium's isolated world. Only rendered website controls are used.
async function surface(profile: string, action: string, expected: string, reply: string, watch: typeof arm): Promise<Data> {
  const path = '/user/' + profile
  const self = location.pathname === '/user/self'
  if (location.origin !== 'https://www.douyin.com' || (!self && location.pathname !== path))
    return { status: '请在抖音登录后打开「我的」' }
  const visible = (e: HTMLElement) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
  const all = (root: HTMLElement, selector: string) => Array.from(root.querySelectorAll<HTMLElement>(selector)).filter(visible)
  const text = (e: HTMLElement) => e.innerText?.replace(/[\u200b\ufeff]/g, '').trim() || ''
  const label = (root: HTMLElement, s: string) => Array.from(root.querySelectorAll<HTMLElement>('span,button,div,a'))
    .reverse().find(e => e.textContent?.includes(s) && visible(e) && text(e) === s)
  const number = document.body.innerText.match(/抖音号\s*[：:]\s*([\w.-]+)/)?.[1]
  if (!number) return { status: '等待登录或读取抖音号' }
  if (action === 'identify') {
    let unread = ''
    if (self) {
      const icon = label(document.body,'消息')
      if (icon) unread = '0'
      for (let row=icon?.parentElement; row && row!==document.body; row=row.parentElement) {
        const value = text(row).replace(/\s/g,'')
        if (value==='消息') continue
        unread = value.match(/^消息[（(]?(\d+)[+）)]*$/)?.[1] || unread
        break
      }
    }
    return { number, role:self?'self':'peer', unread, alias:document.querySelector('h1')?.innerText.trim() || '' }
  }
  const editors = (root: HTMLElement) => all(root, '[contenteditable="true"],textarea')
  const submit = (editor: HTMLElement, area: HTMLElement): Data => {
    if (!reply || text(editor) || (editor as HTMLTextAreaElement).value) return { error: '已有草稿，未覆盖' }
    editor.focus()
    if (document.activeElement !== editor || !document.execCommand('insertText', false, reply))
      return { error: '输入框不支持自动输入，已暂停' }
    if (((editor as HTMLTextAreaElement).value || text(editor)) !== reply || !area.contains(editor))
      return { error: '草稿不一致，未提交' }
    return { state: 'enter' }
  }
  if (self) return {number,role:'self'}
  const name = document.querySelector('h1')?.innerText.trim() || ''
  const fields = editors(document.body).filter(e => e.getBoundingClientRect().width > 100 &&
    (e.getAttribute('placeholder') === '发送消息' || e.parentElement?.innerText.includes('发送消息') ||
      e.querySelector('[data-placeholder="发送消息"]') || e.getAttribute('contenteditable') === 'true'))
  // This state belongs to the isolated world of the hidden, profile-specific tab.
  // A nickname or avatar alone must never authorize an existing conversation.
  const world = window as Window & { inbox?: {
    path: string; number: string; opened: HTMLElement; editor?: HTMLElement; chat?: HTMLElement
  } }
  if (!fields.length) {
    if (action === 'open' || action === 'read') {
      const button = label(document.body, '私信')
      if (button && name) {
        world.inbox = {path, number, opened: button}
        button.click()
      }
    }
    return { number, status: '等待本人私信窗口' }
  }
  if (fields.length !== 1 || !name) return { number, status: '无法唯一确认私信输入框' }
  const editor = fields[0], rect = editor.getBoundingClientRect()
  const header = all(document.body,'[class*="ChatHeadertitle"]').find(e => text(e))
  // 昵称在主页 h1 与聊天标题栏可能差一个装饰 emoji/状态后缀，按字母数字汉字归一化比对。
  const normalizeTitle = (value: string) => value.replace(/[^\p{L}\p{N}_-]+/gu, '').toLowerCase()
  const stale = (status: string) => ({number, status, reconnect: String(!text(editor) &&
    !(editor as HTMLTextAreaElement).value && !editor.querySelector('img,video,[style*="background-image"]'))})
  if (header && normalizeTitle(text(header)) !== normalizeTitle(name)) {
    // Streak badges are separate elements. Never trim digits from an actual nickname.
    const title = document.evaluate('string((.//text()[normalize-space()])[1])', header, null, XPathResult.STRING_TYPE, null).stringValue.trim()
    const suffix = text(header).slice(title.length).trim()
    if (!world.inbox || world.inbox.path !== path || world.inbox.number !== number ||
        !title || title !== name || !text(header).startsWith(title) || !/^(?:\d+|\d+\s*天后消失)$/.test(suffix))
      return stale('等待核对本人会话标题' + (title === name ? '（附加标记）' : '（昵称不一致）'))
  }
  let chat = editor.closest<HTMLElement>('[class*="componentsRightPanelnotHeaderArea"],[class*="componentsRightPanelwrapper"]')
  if (!chat) {
    chat = editor.parentElement
    while (chat && chat !== document.body && !label(chat, name)) chat = chat.parentElement
  }
  if (!chat || chat === document.body || (!header && !label(chat, name)) || chat.getBoundingClientRect().width > rect.width + 360)
    return stale('等待核对私信窗口范围')
  const inbox = world.inbox
  if (inbox && inbox.path === path && inbox.number === number && !chat.contains(inbox.opened)) {
    inbox.editor = editor
    inbox.chat = chat
  }
  const boundDialog = inbox?.path === path && inbox.number === number && inbox.editor === editor && inbox.chat === chat
  if (action === 'open' || action === 'read' || action === 'verify') watch(chat, undefined, action === 'read' ? 3000 : 500)
  const frame = chat.getBoundingClientRect()
  const avatarAt = (e: HTMLImageElement) => {
    const b = e.getBoundingClientRect()
    return b.bottom <= rect.top && b.width >= 24 && b.width <= 54 && Math.abs(b.width-b.height) < 2 &&
      (Math.abs(b.left - frame.left) < 54 || Math.abs(b.right - frame.right) < 54)
  }
  // Consecutive messages from one sender share a single rendered avatar (or none at all),
  // so locate every rendered message node instead of scanning only avatar images.
  const boxes = all(chat, '[data-message-server-id]')
    .filter(e => e.getBoundingClientRect().height > 0)
    .sort((a,b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top)
  let linked = true
  const records: string[][] = []
  const positions: DOMRect[] = []
  const media = new Map<number, HTMLImageElement | HTMLVideoElement>()
  for (const box of boxes.slice(0, 20)) {
    const bounds = box.getBoundingClientRect()
    const bubble = box.querySelector<HTMLElement>('[class*="messageMessageBoxcontentBox"]') || box
    const side = box.querySelector('[class*="isFromMe"]') ? 'out'
      : bubble.getBoundingClientRect().left > frame.left + frame.width/2 ? 'out' : 'in'
    const avatar = all(box, 'img').find(e => avatarAt(e as HTMLImageElement)) as HTMLImageElement | undefined
    const author = avatar?.closest<HTMLAnchorElement>('a[href]')
    if (side==='in' && author && (author.origin!==location.origin || author.pathname!==path))
      return {number, status:'来信头像与绑定主页不一致，未接待'}
    const asset = side === 'in' && [...all(box,'video'), ...all(box,'img')].find(el => {
      const b = el.getBoundingClientRect()
      return el !== avatar && Math.max(b.width, b.height) >= 80 && !el.closest('a[href*="/user/"]')
    })
    let tag = '', fingerprint = ''
    if (asset instanceof HTMLImageElement || asset instanceof HTMLVideoElement) {
      tag = asset instanceof HTMLVideoElement ? '[视频]' : '[图片]'
      media.set(records.length, asset)
      const source = (asset.currentSrc || asset.src).split('?')[0]
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(source))
      fingerprint = Array.from(new Uint8Array(digest)).join('.')
    }
    const bodyEl = box.querySelector<HTMLElement>('[class*="messageMessageBoxmessageBody"]') || box
    const body = tag || text(bodyEl).replace(/\s*(已读|未读)$/, '').trim() || all(box,'img').find(e => e !== avatar)?.getAttribute('alt') || '[表情]'
    if (side==='in' && !author && !records.some(([direction])=>direction==='out')) linked = false
    positions.push(bounds)
    records.push(fingerprint ? [side,body,fingerprint] : [side,body])
  }
  if (action === 'direct') {
    const cut = records.findIndex(([side]) => side === 'out')
    const did = records.length ? JSON.stringify(records.slice(0, cut < 0 ? records.length : cut + 1)) : '[]'
    if (!(linked || boundDialog) || did !== expected) return { state: 'changed', error: '会话有变化，未发送' }
    return submit(editor, editor.parentElement!)
  }
  if (!records.length) return { number, alias:name, empty:String(!!boundDialog), status:'等待首条私信' }
  // Douyin may render a plain avatar instead of an anchor. Only accept it
  // inside the unchanged conversation opened here from the verified profile.
  const source = linked ? 'avatar' : boundDialog ? 'profile' : 'unverified'
  linked = linked || boundDialog
  const direction = records[0][0]
  const count = records.findIndex(([side])=>side==='out')
  const incoming = records.slice(0,count<0 ? records.length : count)
  // Preserve the full conversation fingerprint for send confirmation, but do not
  // fold an older unanswered turn across a displayed time separator into this one.
  if (action==='read' && incoming.length>1) {
    const times = all(chat,'span,div,time').filter(e=>
      /^(?:今天|昨天|星期.?)?\s*\d{1,2}:\d{2}$/.test(text(e))).map(e=>e.getBoundingClientRect().top)
    const boundary = incoming.findIndex((_,i)=>i>0 && times.some(y=>y>=positions[i].bottom && y<positions[i-1].top))
    if (boundary>0) incoming.length = boundary
  }
  const message = incoming.reverse().map(item=>item[1]).join('\n')
  const latest = records[0][1]
  const id = JSON.stringify(records.slice(0, count < 0 ? records.length : count + 1))
  if (action === 'media') {
    if (id !== expected || direction !== 'in' || !linked) return {error:'来信画面来源未确认'}
    const refs: Array<{kind:'image'|'video', url?:string, inline?:string}> = []
    try {
      for (const [i, asset] of media) {
        if (i >= Number(reply)) continue
        if (!asset.isConnected || !visible(asset)) throw Error()
        const kind = asset instanceof HTMLVideoElement ? 'video' : 'image'
        const raw = asset.currentSrc || asset.src
        if (!raw) throw Error()
        if (raw.startsWith('https:')) {
          const src = new URL(raw)
          if (src.origin !== location.origin && !/\.(douyinpic|douyinvod|douyin|bytecdn)\.com$/.test(src.hostname)) throw Error()
          if (asset instanceof HTMLImageElement) await asset.decode()
          refs.unshift({kind, url:src.toString()})
        } else if (raw.startsWith('data:')) {
          refs.unshift({kind, inline:raw})
        } else if (raw.startsWith('blob:')) {
          if (asset instanceof HTMLImageElement) await asset.decode()
          const response = await fetch(raw, {signal:AbortSignal.timeout(15000)})
          const blob = await response.blob()
          if (!response.ok || blob.size > 12*1024*1024) throw Error()
          const inline = await new Promise<string>((resolve,reject) => {
            const file = new FileReader()
            file.onload = () => resolve(String(file.result))
            file.onerror = reject
            file.readAsDataURL(blob)
          })
          refs.unshift({kind, inline})
        } else throw Error()
      }
      if (refs.length) return {mediaRefs:JSON.stringify(refs)}
    } catch { return {error:'抖音画面不可读取或过大，请在小X对话上传原文件'} }
    return {error:'来信画面已变化'}
  }
  if (action === 'verify') {
    const previous = JSON.parse(expected)[0]
    return { visible: String(direction === 'out' && latest === reply && !/发送失败|重新发送/.test(text(chat)) &&
      (!previous || (records.length > 1 && records[1][0] === previous[0] && records[1][1] === previous[1]))) }
  }
  if (action === 'focus' || action === 'mediaDraft' || action === 'pasteImage') {
    if (id !== expected || !linked || (action !== 'mediaDraft' && direction !== 'in'))
      return {state:'changed', error:'来信有变化，未发送'}
    const mediaDraft = () => {
      const inline = !!editor.querySelector('img,video') || /background-image:\s*url/i.test(editor.innerHTML || '')
      const top = editor.getBoundingClientRect().top
      return inline || all(chat,'img,video').some(media => {
        if (media.closest('[data-message-server-id],[class*="ChatHeader"],[class*="messageMessageBox"]')) return false
        const box = media.getBoundingClientRect()
        return box.width >= 24 && box.height >= 24 && box.bottom <= top + 16 && box.bottom >= top - 260
      })
    }
    if (action === 'mediaDraft') return mediaDraft() ? {state:'ready'} : {state:'changed', error:'图片或视频未进入输入框'}
    if (text(editor) || (editor as HTMLTextAreaElement).value?.trim())
      return {error:'输入框已有草稿，未覆盖'}
    editor.focus()
    editor.click()
    if (document.activeElement !== editor) return {error:'无法聚焦输入框'}
    if (action === 'focus') return {state:'focused'}
    const video = reply.startsWith('data:video/')
    if (!video && !reply.startsWith('data:image/')) return {error:'媒体格式不支持'}
    try {
      const blob = await (await fetch(reply)).blob()
      const kind = blob.type.startsWith('video/') ? 'video' : 'image'
      if (!blob.size || blob.size > (kind === 'video' ? 12 : 8) * 1024 * 1024)
        return {error:'图片或视频过大或为空'}
      const ext = kind === 'video' ? (blob.type === 'video/quicktime' ? 'mov' : blob.type.split('/')[1] || 'mp4') : 'png'
      const file = new File([blob], 'xiaox.' + ext, {type: blob.type || (video ? 'video/mp4' : 'image/png')})
      const transfer = new DataTransfer()
      transfer.items.add(file)
      editor.dispatchEvent(new ClipboardEvent('paste', {clipboardData: transfer, bubbles: true, cancelable: true}))
      await new Promise(done => setTimeout(done, 1000))
      if (!mediaDraft()) {
        const inputs = Array.from(document.querySelectorAll<HTMLInputElement>('input[type=file]'))
        const input = inputs.find(el => {
          const accept = (el.accept || '').toLowerCase()
          return !accept || accept.includes('*') || accept.includes(kind)
        })
        if (input) {
          input.files = transfer.files
          input.dispatchEvent(new Event('change', {bubbles: true}))
          await new Promise(done => setTimeout(done, kind === 'video' ? 1800 : 800))
        }
      }
    } catch {
      return {error:'图片或视频粘贴失败'}
    }
    return mediaDraft() ? {state:'ready'} : {state:'changed', error:'图片或视频未进入输入框'}
  }
  if (action === 'send' || action === 'confirm' || action === 'append') {
    const wrongSide = action === 'append' ? direction !== 'out' : action === 'send' && direction !== 'in'
    if (id !== expected || !linked || wrongSide) return { state: 'changed', error: '来信有变化，未发送' }
    if (action === 'confirm') return {state:document.activeElement===editor && ((editor as HTMLTextAreaElement).value || text(editor))===reply?'ready':'changed'}
    return submit(editor, editor.parentElement!)
  }
  const draft = text(editor) || (editor as HTMLTextAreaElement).value
  return { number, alias:name, id, message, direction, clean:String(!draft && boundDialog), channel: 'dm', source, linked: String(linked), status: '本人私信已连接' }
}

function site(partition: Electron.Session, url: string, show: boolean) {
  const win = new BrowserWindow({ width: 1220, height: 840, show, webPreferences: {
    session: partition, sandbox: true, nodeIntegration: false, contextIsolation: true, backgroundThrottling: false,
  } })
  const page = win.webContents
  page.setWindowOpenHandler(() => ({ action: 'deny' }))
  const guard = (e: Electron.Event & { url: string }) => {
    if (new URL(e.url).origin !== origin) e.preventDefault()
  }
  page.on('will-navigate', guard)
  page.on('will-redirect', e => { if (e.isMainFrame) guard(e) })
  void win.loadURL(url).catch(() => { if (!win.isDestroyed()) win.showInactive() })
  return win
}

type ReceptionHost = {
  attach: (sender: Electron.WebContents) => void
  handle: (data: Data) => Promise<Data>
}
let sharedHost: (ReceptionHost & { dispose: () => void }) | undefined

function signTool(payload: string, result = false): string {
  return createHmac('sha256', desktopWorkspaceToken)
    .update((result ? 'xcagi-douyin-tool-result-v1:' : 'xcagi-douyin-tool-v1:') + payload).digest('hex')
}

function postJson(path: string, body: unknown, headers: Record<string, string>, timeoutMs: number): Promise<{ status: number; data: Record<string, any> }> {
  return new Promise((resolve, reject) => {
    const payload = Buffer.from(JSON.stringify(body))
    const signature = createHmac('sha256', desktopWorkspaceToken)
      .update('xcagi-admin-v1:POST:' + path).digest('hex')
    const req = httpRequest({
      host: '127.0.0.1', port: DEFAULT_PORT, path, method: 'POST',
      headers: {
        'Content-Type': 'application/json', 'Content-Length': payload.length,
        'X-XCAGI-Local-Admin': signature, ...headers,
      },
    }, res => {
      const chunks: Buffer[] = []
      res.on('data', c => chunks.push(c))
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8')
        let data: Record<string, any> = {}
        try { data = JSON.parse(text) as Record<string, any> } catch { /* keep status */ }
        resolve({ status: res.statusCode || 500, data })
      })
    })
    req.setTimeout(timeoutMs, () => req.destroy(Error('本机接口响应超时')))
    req.on('error', reject)
    req.end(payload)
  })
}

export function reception(main: BrowserWindow, admin: Electron.WebContents, live: () => boolean, recover: () => Promise<void>) {
  if (sharedHost) { sharedHost.attach(admin); return }
  let self: BrowserWindow | undefined, peer: BrowserWindow | undefined, reader: BrowserWindow | undefined
  let scope = '', profile = '', service = '', owner = '', listening = false
  let pending: Data | undefined
  let lastStatus = '', commentNotice = '', armed = false, detected = 0, generated = 0, submitted = 0
  const guests = new Map<string, BrowserWindow>()
  const fans = new Map<string, BrowserWindow>()
  let lastFanScan = 0
  const guestInfo = new Map<string,{name:string;key:string}>()
  const refreshGuests = new Set<string>()
  let resumeGuest = ''
  const followed = new Set<string>()
  const seen = new Set<string>()
  const ready = new Set<string>()
  let catchup = false, latestDM = false, listenAt = 0, unread = -1, reopening = false
  const delay = (ms: number) => new Promise(resolve=>setTimeout(resolve,ms))
  let loopActive = false, loopGen = 0, stateText = '', count = 0, reviews = 0, reviewReason = '', elapsedText = ''
  let loopTimer: NodeJS.Timeout | undefined, cachedApproval = '', cachedSid = '', cachedCsrf = ''
  let guestsList: string[] = []
  const senders = new Set<Electron.WebContents>()
  const authFile = () => join(app.getPath('userData'), 'douyin-reception-auth.json')
  const readGuests = (obj: Data) => {
    if (!obj || obj.guests === undefined) return
    try {
      const list = typeof obj.guests === 'string' ? JSON.parse(obj.guests) : obj.guests
      if (Array.isArray(list)) guestsList = list.map(String).filter(Boolean)
    } catch { /* 忽略异常好友列表 */ }
  }
  const receptionSnapshot = () => ({
    active: loopActive && listening,
    running: loopActive,
    listening,
    status: stateText || lastStatus || '抖音接待未开启',
    service, owner, profile,
    count, reviews,
    connected: guestInfo.size,
    guest_count: guestsList.length,
    guests: guestsList,
    guestInfo: Object.fromEntries(guestInfo),
  })
  const notify = () => {
    const snap = receptionSnapshot()
    for (const s of senders) if (!s.isDestroyed()) {
      try { s.send('xcagi:reception-event', snap) } catch { /* 窗口销毁中 */ }
    }
  }
  const setState = (text: string) => { stateText = text; notify() }
  async function loadAuthFile(excludeSid = ''): Promise<void> {
    try {
      const saved = JSON.parse(await fs.readFile(authFile(), 'utf8'))
      if (typeof saved.sid === 'string' && saved.sid && saved.sid !== excludeSid) {
        cachedSid = saved.sid
        if (typeof saved.csrf === 'string') cachedCsrf = saved.csrf
      }
    } catch { /* 首次运行无缓存 */ }
  }
  async function refreshAuthAfterFailure(): Promise<void> {
    const failedSid = cachedSid
    for (const s of senders) if (!s.isDestroyed()) {
      await captureAuth(s.session)
      if (cachedSid && cachedSid !== failedSid) return
    }
    cachedSid = failedSid
    await loadAuthFile(failedSid)
  }
  void loadAuthFile()
  async function fetchCsrf(): Promise<string> {
    return new Promise(resolve => {
      const req = httpRequest({ host: '127.0.0.1', port: DEFAULT_PORT, path: '/api/health', method: 'GET' }, res => {
        const raw = res.headers['set-cookie'] || []
        const line = raw.map(v => String(v)).find(v => v.startsWith('csrf_token='))
        res.resume()
        resolve(line ? decodeURIComponent(line.split(';')[0].split('=')[1] || '') : '')
      })
      req.setTimeout(5000, () => req.destroy())
      req.on('error', () => resolve(''))
      req.on('end', () => resolve(''))
      req.end()
    })
  }
  async function captureAuth(ses: Electron.Session, verifyOnly = false) {
    try {
      const cookies = await ses.cookies.get({ url: `http://127.0.0.1:${DEFAULT_PORT}/` })
      const sid = cookies.find(c => c.name === 'admin_session_id')?.value || ''
      if (verifyOnly) return !!sid && sid === cachedSid
      const csrf = decodeURIComponent(cookies.find(c => c.name === 'csrf_token')?.value || '')
      if (sid) {
        cachedSid = sid
        if (csrf) cachedCsrf = csrf
        void fs.writeFile(authFile(), JSON.stringify({ sid: cachedSid, csrf: cachedCsrf }), { mode: 0o600 }).catch(() => {})
      }
    } catch { /* 会话尚未就绪 */ }
    return false
  }
  async function apiPost(path: string, body: Data, timeoutMs = 120_000): Promise<Data> {
    for (let attempt = 0; attempt < 2; attempt++) {
      if (!cachedSid) throw Error('本机管理会话未就绪，请在本机管理端登录后再试')
      if (!cachedCsrf) cachedCsrf = await fetchCsrf()
      const cookie = `admin_session_id=${cachedSid}; csrf_token=${cachedCsrf}`
      const r = await postJson(path, body, {
        'X-Session-ID': cachedSid, 'Cookie': cookie, 'X-CSRF-Token': cachedCsrf, 'X-XCMAX-Client-Shell': 'admin',
      }, timeoutMs)
      if (r.status === 403 && /csrf/i.test(JSON.stringify(r.data))) { cachedCsrf = ''; continue }
      if (r.status >= 400) throw Error(String(r.data.detail?.message || r.data.message || r.data.detail || `本机接口返回 ${r.status}`))
      return r.data as Data
    }
    throw Error('本机接口 CSRF 校验未通过')
  }
  const apiReception = (body: Data) => apiPost('/api/desktop/automation/reception', body)
  const approvalCtx = (): Data => (cachedApproval === 'auto' || cachedApproval === 'full' ? { chat_approval_mode: cachedApproval } : {})
  async function readApproval(sender?: Electron.WebContents): Promise<string> {
    const target = sender && !sender.isDestroyed() ? sender : [...senders].find(s => !s.isDestroyed())
    if (!target) return cachedApproval
    try {
      const raw = await target.executeJavaScript(`localStorage.getItem('xcagi_approval_mode')`, true)
      const parsed = raw ? JSON.parse(String(raw)) : null
      return parsed && parsed.enabled === true && (parsed.mode === 'auto' || parsed.mode === 'full') ? parsed.mode : ''
    } catch { return cachedApproval }
  }
  const stop = () => {
    loopActive = false
    loopGen++
    clearTimeout(loopTimer)
    const windows = [self, peer, reader, ...guests.values(), ...fans.values()]
    guests.clear()
    fans.clear()
    lastFanScan = 0
    guestInfo.clear()
    refreshGuests.clear()
    resumeGuest = ''
    self = peer = reader = pending = undefined
    scope = service = owner = profile = ''
    listening = armed = false
    seen.clear()
    ready.clear()
    commentNotice = ''
    catchup = latestDM = reopening = false
    unread = -1
    stateText = '抖音接待已停止'
    for (const w of windows) if (w && !w.isDestroyed()) w.destroy()
    notify()
  }
  main.once('closed', () => { sharedHost?.dispose(); stop() })
  const reloadProfile = (win: BrowserWindow, slug: string) =>
    win.loadURL(origin + '/user/' + slug).catch(() => console.warn('[小X接待] 原主页重载未完成'))
  const retryAt = new WeakMap<BrowserWindow, number>()
  async function inspect(win: BrowserWindow, action: string, id = '', reply = ''): Promise<Data> {
    const guest = [...guests, ...fans].find(([, w]) => w === win)?.[0]
    if (win.isDestroyed() || (!guest && ![self,peer,reader].includes(win))) throw Error('接待已停止')
    if (!live()) return {status:'等待本机连接恢复'}
    const page = win.webContents
    if (page.isLoadingMainFrame() || !page.getURL().startsWith(origin + '/')) return {status:'等待抖音登录'}
    const comment = action.startsWith('comment:')
    if (comment && action !== 'comment:challenge') {
      // React fiber lives in the main world; stamp stable IDs onto DOM attributes for the isolated probe.
      await page.executeJavaScript('(' + stampCommentFiber.toString() + ')()', true).catch(() => false)
    }
    const args = [guest || profile,action.replace('comment:',''),id,reply].map(v=>JSON.stringify(v)).join(',')
    try {
      const result = await page.executeJavaScriptInIsolatedWorld(1001, [{code: '(' + (comment ? comments : surface).toString() + ')(' + args + ',' + arm.toString() + ')'}])
      if (action === 'open' || action === 'read') {
        if (result?.id || result?.empty === 'true') retryAt.delete(win)
        else if (result?.reconnect === 'true' && !pending && !win.isDestroyed() && live()) {
          const now = Date.now(), due = retryAt.get(win)
          if (!due) retryAt.set(win, now + 6000)
          else if (now >= due) {
            retryAt.set(win, now + 60000)
            console.info('[小X接待] 重新核对原主页', guest ? 'guest' : 'dm', result.status)
            void reloadProfile(win, guest || profile)
          }
        }
      }
      if (action !== 'media' || !result || typeof result.mediaRefs !== 'string') return result
      try {
        const refs = JSON.parse(result.mediaRefs) as Array<{kind?: string, url?: string, inline?: string}>
        if (!Array.isArray(refs) || !refs.length) return {error:'来信画面已变化'}
        const urls: string[] = []
        let total = 0
        for (const ref of refs) {
          const kind = ref.kind === 'video' ? 'video' : 'image'
          if (typeof ref.inline === 'string') {
            urls.push(inlineMediaData(kind, ref.inline))
          } else if (typeof ref.url === 'string') {
            const { mime, bytes } = await fetchMediaBytes(win.webContents.session, ref.url)
            urls.push(`data:${sniffMediaMime(kind, mime, bytes)};base64,${bytes.toString('base64')}`)
          } else throw Error('ref')
          total += urls[urls.length - 1].length
          if (total > MEDIA_MAX_CHARS) throw Error('total')
        }
        return {media:JSON.stringify(urls)}
      } catch { return {error:'抖音画面不可读取或过大，请在小X对话上传原文件'} }
    } catch (error) {
      const message = String(error instanceof Error ? error.message : error)
      if (win.isDestroyed() || page.isDestroyed() || /render frame was disposed|err_aborted|destroyed|navigat/i.test(message)) {
        return {status:'等待页面响应'}
      }
      throw error
    }
  }
  const wake = (w: BrowserWindow): Promise<number> =>
    w.webContents.executeJavaScriptInIsolatedWorld(1001, [{code:'window.wake || 0'}]).catch(()=>0)
  let lastNotesRefresh = 0
  // A leftover work modal covers the whole page and blocks the top bar notification entry.
  async function resetSelfSurface(current: BrowserWindow): Promise<void> {
    if (current !== self || !live() || current.isDestroyed()) return
    const hasModal = await current.webContents.executeJavaScriptInIsolatedWorld(1001, [{
      code: 'Array.from(document.querySelectorAll("[class*=modal-video-container]")).some(e => e.getClientRects().length > 0)',
    }]).catch(() => false)
    if (!hasModal) return
    await current.loadURL(origin + '/user/self').catch(() => undefined)
    for (let i = 0; i < 20; i++) {
      await delay(400)
      if (!live() || current !== self || current.isDestroyed()) return
      const me = await inspect(current,'identify').catch(() => ({} as Data))
      if (me.role === 'self' && me.number) return
    }
  }

  const notesReady = (r: Data) => {
    try { return JSON.parse(String(r.list || '[]')).length > 0 } catch { return false }
  }
  // Douyin's notification popover stays mounted with a stale snapshot. Close and reopen it to fetch fresh rows.
  async function notifications(current: BrowserWindow, refresh = false): Promise<Data> {
    if (refresh && current === self) {
      lastNotesRefresh = Date.now()
      await resetSelfSurface(current)
      if (!live() || current.isDestroyed()) return {}
    }
    let notes = await inspect(current,'comment:read')
    if (!refresh && notesReady(notes)) return notes
    if (refresh && notes.x) {
      // Reset hover position away from the trigger first so returning fires a real mouseenter.
      current.webContents.sendInputEvent({type:'mouseMove', x: 600, y: 320})
      await delay(450)
      const checkOpen = await inspect(current,'comment:read')
      if (checkOpen.tabX && checkOpen.tabY) {
        const tp = {x: Number(checkOpen.tabX), y: Number(checkOpen.tabY)}
        current.webContents.sendInputEvent({type:'mouseDown', button:'left', clickCount:1, ...tp})
        current.webContents.sendInputEvent({type:'mouseUp', button:'left', clickCount:1, ...tp})
        await delay(300)
        current.webContents.sendInputEvent({type:'mouseMove', x: 600, y: 320})
        await delay(250)
      }
      if (!live() || current.isDestroyed()) return notes
      notes = {x: notes.x, y: notes.y}
    }
    if (notes.x && notes.y && !current.isDestroyed()) {
      const point = {x:Number(notes.x),y:Number(notes.y)}
      for (let attempt = 0; attempt < 2; attempt++) {
        current.webContents.sendInputEvent({type:'mouseMove', x: point.x, y: point.y + 6})
        await delay(80)
        current.webContents.sendInputEvent({type:'mouseMove', ...point})
        for (let probe = 0; probe < 4; probe++) {
          await delay(500)
          if (!live() || current.isDestroyed()) return {x: String(point.x), y: String(point.y)}
          const hovered = await inspect(current,'comment:read')
          if (notesReady(hovered)) {
            if (refresh) console.info('[小X接待] 已强制刷新互动通知列表，条数', (JSON.parse(hovered.list) as unknown[]).length)
            return hovered
          }
          if (probe === 1 && attempt === 0) {
            // If hover did not open a fresh list, click the bell once on the first pass.
            current.webContents.sendInputEvent({type:'mouseDown',button:'left',clickCount:1,...point})
            current.webContents.sendInputEvent({type:'mouseUp',button:'left',clickCount:1,...point})
          }
        }
      }
    }
    return await inspect(current,'comment:read')
  }
  // Open the comment's work to view real frames + caption, then restore /user/self so sending can reopen it cleanly.
  async function captureCommentVideo(current: BrowserWindow, id: string): Promise<{media:string; videoText:string; gone?:boolean}> {
    let located = false
    try {
      const notes = await notifications(current)
      if (current !== self || !live()) return {media:'',videoText:'',gone:true}
      const ids = notes.list ? (JSON.parse(notes.list) as Array<{id?:string}>).map(x => x.id) : []
      if (!ids.includes(id)) return {media:'',videoText:'',gone:true}
      located = true
      const loc = await inspect(current,'comment:locate',id)
      if (loc.state !== 'opened') return {media:'',videoText:''}
      await delay(1600)
      let out: {frames?:string[]; imageUrls?:string[]; desc?:string} = {}
      for (let attempt = 0; attempt < 2; attempt++) {
        out = await current.webContents.executeJavaScriptInIsolatedWorld(1001, [
          {code: '(' + commentVideoFrames.toString() + ')()'},
        ]).catch(() => ({})) as {frames?:string[]; imageUrls?:string[]; desc?:string}
        if (out && (out.frames?.length || out.imageUrls?.length || out.desc)) break
        await delay(1200)
      }
      const urls: string[] = []
      for (const f of out?.frames || []) {
        if (typeof f === 'string' && f.startsWith('data:image/jpeg;base64,') && f.length < 500000) urls.push(f)
        if (urls.length >= 3) break
      }
      if (!urls.length) {
        for (const raw of (out?.imageUrls || []).slice(0, 3)) {
          try {
            const {mime, bytes} = await fetchMediaBytes(current.webContents.session, raw)
            const u = `data:${sniffMediaMime('image', mime, bytes)};base64,${bytes.toString('base64')}`
            if (u.length < 1500000) urls.push(u)
          } catch { /* skip unreadable image */ }
        }
      }
      const videoText = String(out?.desc || '').slice(0, 700)
      console.info('[小X接待] 评论视频画面已读取','帧数',urls.length,'文案长度',videoText.length)
      return {media:urls.length ? JSON.stringify(urls) : '',videoText}
    } catch (e) {
      console.warn('[小X接待] 读取评论视频失败', e instanceof Error ? e.message : String(e))
      return {media:'',videoText:''}
    } finally {
      if (located && current === self && live() && !current.isDestroyed()) {
        await current.loadURL(origin + '/user/self').catch(() => undefined)
        for (let i = 0; i < 20; i++) {
          await delay(400)
          if (!live() || current !== self || current.isDestroyed()) break
          const me = await inspect(current,'identify').catch(() => ({} as Data))
          if (me.role === 'self' && me.number) break
        }
      }
    }
  }
  // Keep the writing page alive. Its optimistic preview cannot prove publication.
  async function published(current: BrowserWindow, id: string, reply: string) {
    const check = reader = site(current.webContents.session, origin + '/user/self', false)
    check.webContents.setAudioMuted(true)
    try {
      let opened = false, last = ''
      for (let i=0; i<45 && current===self && check===reader; i++) {
        await delay(500)
        if (!live()) await recover()
        if (!opened) {
          const me = await inspect(check,'identify')
          if (me.number!==service || me.role!=='self') continue
          const notes = await notifications(check)
          if (!notes.list) continue
          opened = (await inspect(check,'comment:reopen',id)).state==='opened'
          if (opened) console.info('[小X接待] 已独立重开原评论')
        } else {
          const proof = await inspect(check,'comment:published',id,reply)
          if (proof.visible==='true') return true
          if (proof.state==='expand') clickPagePoint(check, Number(proof.x), Number(proof.y))
          else if (proof.state==='wait-target' && i%12===11) opened = false
          if (proof.state && last!==proof.state) console.info('[小X接待] 独立核对',last=proof.state)
        }
      }
      return false
    } finally {
      if (check===reader) reader = undefined
      if (!check.isDestroyed()) check.destroy()
    }
  }
  async function verifySent(win: BrowserWindow, id: string, reply: string): Promise<boolean> {
    do {
      const proof = await inspect(win, 'verify', id, reply)
      if (proof.visible === 'true') return true
      if (proof.visible === 'false') await wake(win)
      else await delay(500)
    } while (Date.now() - submitted < 6000 && !win.isDestroyed())
    return false
  }
  async function directSend(text: string, guest = ''): Promise<Record<string, unknown>> {
    if (!listening || !self || self.isDestroyed()) return { success: false, message: '抖音接待未在运行，请先 douyin_start' }
    if (pending) return { success: false, retryable: true, message: '正在处理当前来信，请稍后重试' }
    let target: BrowserWindow | undefined
    if (guest) {
      if (!guestsList.includes(guest)) return { success: false, message: '目标不在仅聊天好友名单中，未发送（可先用 douyin_contacts 添加）' }
      target = guests.get(guest)
      if (!target || target.isDestroyed()) {
        await handle({ action: 'observe', guests: JSON.stringify(guestsList) })
        target = guests.get(guest)
      }
      if (!target || target.isDestroyed()) return { success: false, message: '好友会话窗口尚未就绪，请稍后重试' }
    } else {
      target = peer
      if (!target || target.isDestroyed()) return { success: false, message: '本人私信会话尚未就绪' }
    }
    const current = self, win = target
    if (!current || !win) return { success: false, message: '会话窗口未就绪' }
    let snap = await inspect(win, 'read')
    if (!snap.id) snap = await inspect(win, 'open')
    if (current !== self || !live()) return { success: false, message: '接待已停止' }
    if (!snap || snap.error || (guest ? snap.channel !== 'dm' : snap.number !== owner)) {
      return { success: false, message: String(snap?.status || snap?.error || '目标会话身份未确认，未发送') }
    }
    if (pending) return { success: false, message: '有正在处理的来信，未插入主动发送' }
    const expected = snap.id || '[]'
    const prep = await inspect(win, 'direct', expected, text)
    if (prep.state !== 'enter') return { success: false, message: prep.error || prep.status || '草稿未就绪，未发送' }
    const check = await inspect(win, 'confirm', expected, text)
    if (check.state !== 'ready' || current !== self || !live()) return { success: false, message: '发送前输入焦点或草稿已变化，未发送' }
    generated = Date.now(); submitted = Date.now()
    win.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Enter' })
    win.webContents.sendInputEvent({ type: 'keyUp', keyCode: 'Enter' })
    if (await verifySent(win, expected, text)) return { success: true, message: '已发送并在原会话读回', guest, text }
    return { success: false, requires_reconciliation: true, message: '发送状态未确认，请在抖音核对，勿重发' }
  }
  type LoopBinding = { scope: string; profile: string }
  async function followupRun(id: number, b: LoopBinding, followupId: string) {
    let failures = 0
    while (loopActive && id === loopGen && followupId) {
      try {
        const call = await apiReception({ ...b, action: 'followup_wait', followup: followupId })
        if (!loopActive || id !== loopGen) return
        if (call.error) throw Error(call.error)
        if (call.action === 'idle') return
        if (call.action !== 'followup') { await delay(2500); continue }
        failures = 0
        const result = await handle({ action: 'followup', scope: b.scope, profile: b.profile, followup: followupId, reply: call.reply })
        if (!loopActive || id !== loopGen) return
        if (result.error || result.action !== 'receipt') { await delay(3000); continue }
        const record = await apiReception({ ...b, ...result, action: 'followup_receipt', followup: followupId })
        if (record.action === 'recorded') return
        throw Error(record.error || '任务回执尚未写入')
      } catch {
        if (!loopActive || id !== loopGen || ++failures > 40) return
        await delay(3000)
      }
    }
  }
  // Full approval only lives in the active chat. Ask again at the click boundary.
  let approval: {id: string; resolve: (mode: string) => void} | undefined
  async function followMode() {
    if (!cachedSid || approval) return ''
    const id = randomUUID()
    try {
      return await new Promise<string>(resolve => {
        approval = {id, resolve}
        for (const s of senders) if (!s.isDestroyed()) s.send('xcagi:reception-event', {followApproval: id})
        setTimeout(() => resolve(''), 1500)
      })
    } finally { approval = undefined }
  }
  async function followWorker(id: number, b: LoopBinding) {
    while (loopActive && id === loopGen) {
      try {
        const sid = cachedSid
        const call = await apiReception({ ...b, action: 'follow_wait' })
        if (!loopActive || id !== loopGen) return
        if (!sid || sid !== cachedSid) continue
        if (call.action === 'busy') { await delay(500); continue }
        if (call.action !== 'douyin_follow') { await delay(call.action === 'idle' ? 50 : 3000); continue }
        const result = await handle(call)
        if (result.action !== 'follow_result') throw Error(result.error || '未取得关注回执')
        await apiReception({ ...b, ...result })
      } catch {
        if (!loopActive || id !== loopGen) return
        await delay(3000)
      }
    }
  }
  let lastRosterAt = 0
  async function tick(id: number, b: LoopBinding, fails = 0): Promise<void> {
    if (!loopActive || id !== loopGen) return
    try {
      if (!live()) await recover()
      if (Date.now() - lastRosterAt > 30000) {
        lastRosterAt = Date.now()
        try { readGuests(await apiReception({ action: 'open' })) } catch { /* 下轮再同步名单 */ }
      }
      const ev = await handle({ action: 'observe', guests: JSON.stringify(guestsList), ...approvalCtx() })
      if (!loopActive || id !== loopGen) return
      if (ev.error) throw Error(ev.error)
      if (ev.status) setState(ev.status)
      let baseStatus = ev.status || ''
      if (ev.action) {
        const started = Date.now()
        const envelope: Data = { ...ev, profile: b.profile, scope: b.scope, ...(ev.channel === 'dm' ? approvalCtx() : {}) }
        let decision = await apiReception(envelope)
        const deadline = Date.now() + 240000
        while (decision.action === 'watch' && loopActive && id === loopGen) {
          if (Date.now() > deadline) { decision = { action: 'skip', event: envelope.event || '', review: '小X回复超时，请在本机小X查看原任务' }; break }
          setState(String(decision.status || '小X正在执行原任务'))
          await delay(1500)
          if (!loopActive || id !== loopGen) return
          decision = await apiReception({ ...envelope, action: 'watch' })
        }
        if (!loopActive || id !== loopGen) return
        if (decision.error) throw Error(decision.error)
        const followup = decision.followup || ''
        readGuests(decision)
        if (decision.review) { reviews++; reviewReason = decision.review }
        let receipt = await handle(decision)
        if (!loopActive || id !== loopGen) return
        if (decision.action === 'listen' && !receipt.error) {
          try {
            for (const pendingId of JSON.parse(decision.followups || '[]') as string[]) void followupRun(id, b, pendingId)
          } catch { /* 未完成回执列表异常时忽略 */ }
        }
        if (receipt.action === 'claim') {
          const claim = await apiReception({ ...receipt, scope: b.scope, profile: b.profile })
          if (!loopActive || id !== loopGen) return
          if (claim.action !== 'recorded') throw Error(claim.error || '发送记录有变化，未提交')
          receipt = await handle({ ...decision, action: 'commit' })
        }
        if (!loopActive || id !== loopGen) return
        if (receipt.error) throw Error(receipt.error)
        if (receipt.action === 'receipt') {
          const record = await apiReception({ ...receipt, scope: b.scope, profile: b.profile })
          if (record.action !== 'recorded') throw Error(record.error || '回执尚未写入，勿重发')
          count++
          elapsedText = ' · 最近一条从识别到记录 ' + ((Date.now() - started) / 1000).toFixed(1) + ' 秒'
        }
        if (!loopActive || id !== loopGen) return
        if (followup) void followupRun(id, b, followup)
        if (receipt.status) baseStatus = receipt.status
      }
      const text = baseStatus.replace(/ · 已确认.*$/, '')
        + (count ? ' · 已确认 ' + count + ' 条' + elapsedText : '')
        + (reviews ? ' · 待人工处理 ' + reviews + ' 条（' + reviewReason + '）' : '')
      setState(text)
      fails = 0
      if (loopActive && id === loopGen) {
        if (ev.watch || ev.action) void tick(id, b)
        else loopTimer = setTimeout(() => void tick(id, b), 3000)
      }
    } catch (e) {
      if (!loopActive || id !== loopGen) return
      const msg = e instanceof Error ? e.message : String(e)
      if (pending) {
        // pending is cleared before commit/Enter; one unsent draft must never kill fan DM and comment reception.
        console.warn('[小X接待] 本条草稿未完成发送，跳过本条并继续接待：', msg)
        const skipped = pending.event
        pending = undefined
        seen.add(skipped)
        if (seen.size > 500) seen.delete(seen.values().next().value as string)
        await resetSelfSurface(self as BrowserWindow)
        if (!loopActive || id !== loopGen) return
        setState('上一条评论未确认发送已跳过 · 接待继续运行中')
        loopTimer = setTimeout(() => void tick(id, b, 0), 2000)
        return
      }
      if (fails >= 4) { loopActive = false; setState(msg + '（接待已暂停，可重新开启）'); return }
      setState(msg + '（正在重试…）')
      loopTimer = setTimeout(() => void tick(id, b, fails + 1), 8000)
    }
  }
  async function loopStart(mode = 'new', approval?: string, profileOverride = ''): Promise<Record<string, unknown>> {
    if (loopActive && listening && self && !self.isDestroyed()) return receptionSnapshot()
    if (approval !== undefined) cachedApproval = approval
    else cachedApproval = await readApproval()
    if (!live()) await recover()
    const config = await apiReception({ action: 'open' })
    if (config.error || !config.scope) throw Error(config.error || '未取得接待授权')
    readGuests(config)
    const targetProfile = config.profile || profileOverride
    if (!/^[\w-]{16,128}$/.test(targetProfile)) throw Error('请补充已绑定的本人抖音主页地址')
    const opened = await handle({ action: 'open', scope: config.scope, profile: targetProfile, noninteractive: 'true', mode })
    if (opened.error) throw Error(opened.error)
    loopActive = true
    count = 0; reviews = 0; reviewReason = ''; elapsedText = ''
    const id = ++loopGen
    const b = { scope: config.scope, profile: targetProfile }
    setState('正在核对已保存的抖音登录状态…')
    void tick(id, b)
    if (config.authority === 'primary') void followWorker(id, b)
    return receptionSnapshot()
  }
  async function executeTool(tool: string, p: Data): Promise<Record<string, unknown>> {
    if (tool === 'status') { const s = receptionSnapshot(); return { success: true, ...s, message: s.status } }
    if (tool === 'start') {
      try { await loopStart(String(p.mode || 'new')); return { success: true, ...receptionSnapshot(), message: '抖音常驻接待已开启' } }
      catch (e) { return { success: false, message: e instanceof Error ? e.message : String(e) } }
    }
    if (tool === 'stop') { stop(); return { success: true, ...receptionSnapshot(), message: '抖音接待已停止' } }
    if (tool === 'send') return directSend(String(p.text || ''), String(p.guest || ''))
    if (tool === 'contacts_sync') {
      try { readGuests(await apiReception({ action: 'open' })) } catch { /* 保留现有名单 */ }
      return { success: true, guests: guestsList, count: guestsList.length }
    }
    return { success: false, message: `未知桌面工具指令：${tool}` }
  }
  async function runToolPoller() {
    await delay(1500)
    while (!main.isDestroyed()) {
      try {
        if (!cachedSid || !hasVerifiedDesktopBackend()) {
          for (const s of senders) if (!s.isDestroyed()) await captureAuth(s.session)
          if (!cachedSid || !hasVerifiedDesktopBackend()) { await delay(3000); continue }
        }
        const call = await apiPost('/api/desktop/automation/douyin-tools', { action: 'tool_wait' }, 35_000)
        if (call.action !== 'douyin_tool') {
          if (call.error) await refreshAuthAfterFailure()
          await delay(call.action === 'busy' ? 2000 : call.error ? 4000 : 50)
          continue
        }
        const raw = String(call.payload || ''), sig = Buffer.from(String(call.signature || '')), expected = Buffer.from(signTool(raw))
        if (!sig.length || sig.length !== expected.length || !timingSafeEqual(sig, expected)) continue
        const cmd = JSON.parse(raw)
        if (!cmd || cmd.id !== call.id || !Number.isSafeInteger(cmd.issued) || Math.abs(Date.now() - cmd.issued) > 30000) continue
        let out: Record<string, unknown>
        try { out = await executeTool(String(cmd.tool || ''), (cmd.params || {}) as Data) }
        catch (e) { out = { success: false, message: e instanceof Error ? e.message : String(e) } }
        const result = JSON.stringify({ id: call.id, ...out })
        await apiPost('/api/desktop/automation/douyin-tools', { action: 'tool_result', id: call.id, result, signature: signTool(result, true) }, 20_000).catch(async () => { await refreshAuthAfterFailure() })
      } catch {
        await refreshAuthAfterFailure()
        await delay(3000)
      }
    }
  }
  async function handle(data: Data): Promise<Data> {
    if (typeof data.chat_approval_mode === 'string') cachedApproval = data.chat_approval_mode
    if (data.action === 'status') return receptionSnapshot() as unknown as Data
    if (data.action === 'stop') { stop(); return {} }
    if (data.action === 'resident_start') {
      try { await loopStart(data.mode || 'new', data.chat_approval_mode, data.profile || ''); return receptionSnapshot() as unknown as Data }
      catch (e) { return { error: e instanceof Error ? e.message : String(e) } }
    }
    if (!live()) await recover()
    if (!live()) return data.action==='observe' ? {status:'等待本机连接恢复'} : {error:'本机连接中断，未操作'}
    if (data.action === 'observe' && data.guests) readGuests(data)
    if (data.action === 'open') {
      if (!/^[a-f0-9]{64}$/.test(data.scope) || !/^[\w-]{16,128}$/.test(data.profile)) return {error:'请核对绑定'}
      if (self && !self.isDestroyed()) {
        if (scope === data.scope && profile === data.profile) { readGuests(data); return {} }
        return {error:'接待窗口已打开，请先停止后重开'}
      }
      let response = 0
      if (data.noninteractive === 'true') response = data.mode === 'unreplied' ? 2 : data.mode === 'latest' ? 3 : 1
      else response = (await dialog.showMessageBox(main, {
        type:'question', buttons:['取消','仅接待新消息','同时处理未回复来信','只补最新私信'], defaultId:0, cancelId:0,
        message:'允许小X在独立抖音窗口开启自动接待？',
        detail:'本人私信和评论按下方选择处理。已添加的仅聊天好友只接待新私信，不执行任务或访问个人记忆。只补最新私信会跳过更早的内容。选择同时处理将合并此人最近连续私信，并检查今天最近两条评论和提及。核实发件人的私信沿用本机当前审批模式。主管理员选择全权限自动时，普通任务可直接执行。已读回的互动写入个人记忆。公开评论不读取私密内容。关闭窗口停止。'
      })).response
      if (![1,2,3].includes(response) || !live() || self) return {error:'未启用'}
      catchup = response === 2
      latestDM = response === 3
      scope = data.scope
      profile = data.profile
      const partition = session.fromPartition('persist:douyin-' + scope)
      partition.setPermissionRequestHandler((_w,_p,grant)=>grant(false))
      partition.setPermissionCheckHandler(()=>false)
      self = site(partition, origin + '/user/self', true)
      self.once('closed', stop)
      return {}
    }
    if (!self || self.isDestroyed()) return {error:'独立窗口已关闭'}
    const current = self
    if (data.action === 'douyin_follow' && listening) {
      const sid = cachedSid
      return follow(data, scope, service, url => site(current.webContents.session, url, false),
        () => sid===cachedSid && current===self && listening && !current.isDestroyed() && live(),
        () => inspect(current, 'identify'), followed, async name => {
          await notifications(current)
          return inspect(current,'comment:fan',name)
        }, followMode)
    }
    if (data.action==='guest_latest') {
      const info = guestInfo.get(data.guest)
      if (!listening || data.scope!==scope || !info?.key || info.key!==data.event || pending || resumeGuest)
        return {error:'会话已变化或正在回复，请检查最新来信'}
      resumeGuest = info.key
      return {status:'已选择这位好友的最新来信，正在核对'}
    }
    if (data.action === 'observe' && listening && data.guests && !pending) {
      const targets: string[] = JSON.parse(data.guests)
      for (const [slug, win] of guests) if (!targets.includes(slug) || win.isDestroyed()) {
        if (guestInfo.get(slug)?.key===resumeGuest) resumeGuest=''
        guestInfo.delete(slug)
        refreshGuests.delete(slug)
        guests.delete(slug)
        ready.delete(slug)
        if (!win.isDestroyed()) win.destroy()
      }
      for (const slug of targets) if (slug!==profile && /^[\w-]{16,128}$/.test(slug) && !guests.has(slug)) {
        const win = site(current.webContents.session, origin + '/user/' + slug, false)
        win.webContents.setAudioMuted(true)
        guests.set(slug, win)
      }
    }
    if (data.action === 'observe' && pending) return {error:'原来信无法确认，请核对后重新开启'}
    let woke = 0
    if (data.action === 'observe' && armed && peer) {
      armed = false
      const waiting = [...guests].filter(([slug])=>guestInfo.has(slug) && !refreshGuests.has(slug))
      woke = await Promise.race([wake(current), wake(peer), ...waiting.map(([,win])=>wake(win))])
      if (!live() && current===self) await recover()
      if (!live() || current!==self) return {status:'等待本机连接恢复'}
    }
    const reading = (data.action==='observe' || data.action==='followup') && listening && peer
    const [me, snapshot] = await Promise.all([inspect(current,'identify'),reading && inspect(reading,ready.has('dm') && !reopening ? 'read' : 'open')])
    if (!me.number) return data.action==='send' ? {error:'接待号未确认'} : {status:me.status || '等待接待主页'}
    if (me.role !== 'self') return {error:'请返回接待号主页'}
    if (!live() || current !== self) return {status:'等待本机连接恢复'}
    if (!peer) {
      service = me.number
      peer = site(current.webContents.session, origin + '/user/' + profile, false)
      peer.once('closed', stop)
    }
    if (service !== me.number) return {error:'接待账号已改变'}
    const chat = peer
    const other = snapshot || await inspect(chat, 'identify')
    if (!other.number) return data.action==='send' ? {error:'本人主页未确认'} : {status:'等待本人主页'}
    if (snapshot ? other.role==='self' : other.role !== 'peer') return {error:'本人主页不匹配'}
    if (owner && owner !== other.number) return {error:'本人账号已改变'}
    owner = other.number
    if (data.action === 'listen' && data.scope === scope && !listening) {
      listenAt = Date.now()
      listening = true
      current.webContents.setAudioMuted(true)
      chat.webContents.setAudioMuted(true)
      const args = ['profile',profile,false,owner].map(v=>JSON.stringify(v)).join(',')
      const inspectRelation = async ():Promise<Data> => chat.webContents.executeJavaScriptInIsolatedWorld(1001, [
        {code:'('+inspectFollow.toString()+')('+args+')'}
      ]).catch(()=>({state:'unavailable'}))
      let relation = await inspectRelation()
      if (relation.state==='loading' && !chat.isDestroyed()) {
        await delay(350)
        relation = await inspectRelation()
      }
      console.info('[小X接待] 本人主页关注状态只读',relation.state,relation.detail || '')
      await inspect(chat,'open')
      return {status:'已绑定，正在建立接待基线',relation:relation.state}
    }
    if (!listening) return {action:'bind',service,owner,alias:other.alias || '',status:'正在核对等级与账号'}
    if (data.action === 'skip' && data.event === pending?.event) {
      pending = undefined
      return {status:'已跳过已登记来信'}
    }
    async function verified(win: BrowserWindow, id: string) {
      do {
        const proof = await inspect(win,'verify',id,data.reply)
        if (proof.visible==='true') return true
        if (proof.visible==='false') await wake(win)
        else await delay(500)
      } while (Date.now()-submitted < 4000 && current===self)
      return false
    }
    if (['send','commit','readback'].includes(data.action)) {
      const event = pending
      if (data.action==='send') generated = Date.now()
      if (!event || data.event !== event.event || data.scope !== scope || !data.reply || Array.from(data.reply).length > (event.channel === 'dm' ? 240 : event.channel === 'fan' ? 200 : 80))
        return {error:'发送目标不匹配'}
      const win = event.channel === 'fan' ? fans.get(event.guest) : event.guest ? guests.get(event.guest) : event.channel === 'dm' ? chat : current
      if (!win || win.isDestroyed()) return {error:'接待会话已关闭'}
      const isComment = event.channel==='comment'
      const media = typeof data.media === 'string' && data.media.length <= MEDIA_MAX_CHARS
        && (data.media.startsWith('data:image/') || data.media.startsWith('data:video/'))
        ? data.media : ''
      if (media) {
        if (isComment) return {error:'评论不支持图片或视频发送'}
        if (data.action === 'send') event.media = media
      }
      const receipt = () => {
        if (data.action==='commit') console.info('[小X接待] 已读回',event.channel,'读回ms',Date.now()-submitted,'识别至读回ms',Date.now()-detected)
        return {action:'receipt',service,owner,guest:event.guest || '',channel:event.channel,event:event.event,reply:data.reply,status:'已在原会话读回'}
      }
      if (data.action==='readback') {
        pending=undefined
        if (!isComment || !await published(current,event.id,data.reply)) return {status:'待核对，未重复发送'}
        if (current!==self || !live()) return {error:'接待已停止'}
        console.info('[小X接待] 既有评论已独立读回')
        return receipt()
      }
      let result: Data
      let outboundMedia = ''
      if (data.action === 'commit') {
        if (!event.reply || event.reply !== data.reply) return {error:'草稿已变化'}
        outboundMedia = event.media || ''
        pending = undefined
        result = {state:'enter'}
      } else if (isComment) {
        if (data.prior==='unconfirmed') {
          const skip = () => { pending=undefined; return {status:'保留待核对评论'} }
          if (!catchup) return skip()
          const answer = await dialog.showMessageBox(main, {
            type:'question', buttons:['保留待核对','确认未收到，补回一次'], defaultId:0, cancelId:0,
            message:'本人确认未收到这条评论回复？',
            detail:'原评论：'+JSON.parse(event.id)[2]+'\n原回复：'+data.reply+'\n仅在本人未收到、原评论仍无该回复时补发一次。'
          })
          if (current!==self || pending!==event || !live()) return {error:'接待授权已变化'}
          if (answer.response!==1) return skip()
          event.recovery='confirmed'
        }
        // A native dialog removes hover. Reopen the notification list and wait for the same event.
        result = {}
        for (let i=0; i<20 && current===self && live(); i++) {
          const notes = await notifications(current, i > 0 && i % 5 === 0)
          if (notes.list && JSON.parse(notes.list).some((item: Data)=>item.id===event.id)) {
            result = await inspect(win,'comment:locate',event.id)
            if (result.state==='opened' || result.error) break
          }
          await delay(1000)
        }
        if (result.state!=='opened') {
          console.warn('[小X接待] 评论未定位到原评论，已恢复主页', result.state || '', result.error || '')
          await resetSelfSurface(current)
          if (result.error === '此条已回复') {
            pending = undefined
            commentNotice = '此条已回复'
            return {status:commentNotice}
          }
          return {error: result.error || '找不到原评论入口'}
        }
        for(let n=0;n<=25;n++){
          if (n) await delay(500)
          if (!live() || current!==self || pending!==event) break
          result = await inspect(win,'comment:target',event.id,data.reply)
          if (result.state==='expand') { clickPagePoint(win, Number(result.x), Number(result.y)); continue }
          if(result.state==='targeted'||result.error) break
        }
        if (result.state!=='targeted') {
          // No editor was opened. Leave the draft unsent without taking down the DM listener.
          if (!live() || current!==self || pending!==event) return {error:'接待已停止'}
          pending = undefined
          commentNotice = result.error || '未确认原评论作者和内容，未发送'
          await resetSelfSurface(current)
          return {status:commentNotice}
        }
        // Observe the rendered selection and draft. Neither probe writes to the editor.
        const rendered = async (action: string) => {
          const end = Date.now()+450
          await Promise.race([delay(450), win.webContents.executeJavaScriptInIsolatedWorld(1001, [{
            code:'new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))'
          }]).catch(()=>false)])
          let probe = await inspect(win,action,event.id,data.reply)
          if (!['insert','enter','ready'].includes(probe.state) && Date.now()<end) {
            await delay(end-Date.now())
            probe = await inspect(win,action,event.id,data.reply)
          }
          return probe
        }
        result=await rendered('comment:submit')
        if (result.state==='insert' && live() && current===self) {
          // Use Chromium's editing pipeline so the controlled editor retains the text after rendering.
          await win.webContents.insertText(data.reply)
          result = {state:'enter'}
        }
        if (result.state==='enter') {
          const prepared=await rendered('comment:confirm')
          if (prepared.state!=='ready') {
            console.info('[小X接待] 评论未提交',prepared.state,prepared.status,prepared.error)
            pending = undefined
            commentNotice = prepared.error || prepared.status || '评论尚未就绪，未发送'
            await resetSelfSurface(current)
            return {status:commentNotice}
          }
        }
      } else if (event.media) {
        const prepared = await inspect(win,'pasteImage',event.id,event.media)
        if (prepared.state !== 'ready') return {error: prepared.error || '图片未进入输入框'}
        result = {state:'enter'}
      } else {
        result = await inspect(win,'send',event.id,data.reply)
        if (result.state==='changed') {
          seen.delete(event.event)
          pending = undefined
          return {status:'来信有更新，正在合并'}
        }
      }
      if (result.state === 'enter') {
        if (data.action === 'send') {
          console.info('[小X接待] 草稿就绪',event.channel,'准备编辑器ms',Date.now()-generated)
          event.reply = data.reply
          return {action:'claim',service,owner,guest:event.guest || '',channel:event.channel,event:event.event,reply:data.reply,recovery:event.recovery || ''}
        }
        // Never send a global key. Only submit the draft to its own web contents.
        if (!live() || win.isDestroyed() || (win!==self && win!==peer && win!==guests.get(event.guest) && win!==fans.get(event.guest))) return {error:'操作已停止'}
        const check = outboundMedia
          ? await inspect(win,'mediaDraft',event.id)
          : await inspect(win,isComment?'comment:confirm':'confirm',event.id,data.reply)
        if (check.state!=='ready' || !live() || win.isDestroyed()) {
          console.info('[小X接待] 发送前已停止',event.channel,check.state,check.status,check.error)
          return {error:check.error || check.status || '发送前输入焦点或草稿已变化'}
        }
        submitted = Date.now()
        console.info('[小X接待] 提交',event.channel,'生成ms',generated-detected,'准备ms',submitted-generated)
        win.webContents.sendInputEvent({type:'keyDown',keyCode:'Enter'})
        win.webContents.sendInputEvent({type:'keyUp',keyCode:'Enter'})
      } else return {error:result.error || '无法确认发送目标'}
      if (isComment) {
        // Verification belongs to the account holder. Keep the source page while they finish.
        let waiting = false
        while (current===self && !current.isDestroyed()) {
          await delay(750)
          if (!live()) await recover()
          const state = await inspect(current,'comment:challenge')
          if (state.state==='waiting') {
            if (!waiting) {
              current.show()
              console.info('[小X接待] 等待抖音本人验证')
            }
            waiting=true
            continue
          }
          if (await published(current,event.id,data.reply)) {
            if (current!==self || !live()) return {error:'接待已停止'}
            void current.loadURL(origin + '/user/self').catch(()=>undefined)
            console.info('[小X接待] 评论已独立读回')
            return receipt()
          }
          if ((await inspect(current,'comment:challenge')).state!=='waiting') break
        }
        return {error:'新窗口未确认评论，保留记录，下次仅核对不重发'}
      }
      if (await verified(win,event.id)) return receipt()
      return {error:'发送状态未确认，已暂停，请在抖音核对，勿重发'}
    }
    const dm = snapshot || await inspect(chat,'read')
    if (data.action === 'followup') {
      if (data.scope !== scope || !listening) return {error:'接待授权已变化'}
      if (pending) return {status:'正在处理当前来信'}
      if (dm.number !== owner) return {status:'正在核对本人会话'}
      if (!data.reply || Array.from(String(data.reply)).length > 240) return {error:'回复内容不匹配'}
      if (!dm.id || dm.direction !== 'out' || dm.clean !== 'true') return {status:'等待当前会话就绪'}
      const sent = await inspect(chat, 'append', dm.id, data.reply)
      if (sent.state !== 'enter') return {error: sent.error || sent.status || '无法确认发送目标'}
      await delay(150)
      const check = await inspect(chat, 'confirm', dm.id, data.reply)
      if (check.state !== 'ready' || current !== self || !live()) return {status:'发送前输入焦点或草稿已变化'}
      generated = Date.now()
      submitted = Date.now()
      console.info('[小X接待] 提交任务回执 dm')
      chat.webContents.sendInputEvent({type:'keyDown',keyCode:'Enter'})
      chat.webContents.sendInputEvent({type:'keyUp',keyCode:'Enter'})
      if (await verified(chat,dm.id))
        return {action:'receipt', service, owner, guest:'', channel:'dm', event:data.followup || '', reply:data.reply, status:'已在原会话读回'}
      return {error:'发送状态未确认，请在抖音核对，勿重发'}
    }
    const changedInbox = !!me.unread && unread >= 0 && Number(me.unread) > unread
    if (me.unread) unread = Number(me.unread)
    const refreshOwner = changedInbox && !reopening && dm.clean === 'true' && seen.has(hash('dm'+dm.id))
    if (dm.id) reopening = false
    const notes = await notifications(current, Date.now() - lastNotesRefresh > 15000)
    if (current!==self || !live()) return {status:'等待本机连接恢复'}
    const events: Data[] = []
    function collect(item: Data, guest = '', channelOverride = '') {
      if (!item.id) return
      const channel = channelOverride || (guest ? 'guest' : 'dm')
      const key = guest || channel
      const rows: string[][] = JSON.parse(item.id)
      const fingerprint = (id: string) => hash(channel + guest + id)
      if (!ready.has(key)) {
        ready.add(key)
        if (channel === 'guest' || (channel === 'dm' && !catchup && !latestDM)) return void seen.add(fingerprint(item.id))
        if (channel === 'dm' && latestDM) item.message = rows[0][1]
      }
      if (item.direction !== 'in' || !item.message || seen.has(fingerprint(item.id))) return
      if (channel === 'fan' && (item.linked !== 'true' || /对方回复或关注你之前|请礼貌发言|抖音自律公约/.test(item.message))) return
      if (item.message.length < 90 && /你撤回了一条消息|对方撤回了一条消息/.test(item.message)) return
      const split = rows.findIndex((_, i) => i>0 && seen.has(fingerprint(JSON.stringify(rows.slice(i)))))
      if (split>0) {
        const fresh = rows.slice(0,split).reverse().map(r=>r[1]).join('\n')
        if (item.message.endsWith(fresh)) item.message = fresh
      }
      let n = 0
      while (n < rows.length && rows[n][0] === 'in') {
        n++
        if (rows.slice(0,n).reverse().map(r=>r[1]).join('\n') === item.message) break
      }
      if (rows.slice(0,n).some(r => r[2])) item.mediaCount = String(n)
      events.push({...item,channel,guest})
    }
    collect(dm)
    if (dm.direction==='out' && dm.id) seen.add(hash('dm'+dm.id))
    let connected = 0
    const snapshots = await Promise.all([...guests].map(async ([slug,win])=>({
      slug,win,item:await inspect(win, ready.has(slug) && !refreshGuests.has(slug) ? 'read' : 'open')
    })))
    if (current!==self || !live()) return {status:'接待已停止'}
    for (const {slug,win,item} of snapshots) {
      if (guests.get(slug)!==win || !item.number || item.number===owner || item.number===service ||
          (!item.id && item.empty!=='true')) { guestInfo.delete(slug); continue }
      const key = item.id ? hash('guest'+slug+item.id) : ''
      const before = guestInfo.get(slug)
      const incoming = item.direction==='in' && item.linked==='true'
      const resuming = !!resumeGuest && (before?.key===resumeGuest || key===resumeGuest)
      if (resuming) {
        if (resumeGuest===key && incoming) {
          seen.delete(key)
          const rows:string[][]=JSON.parse(item.id)
          if (/^\[[^\]]+\]$/.test(item.message) && rows[1]?.[0]==='in')
            item.message=rows[1][1]+'\n'+item.message
        }
        resumeGuest=''
      }
      const refreshed = refreshGuests.delete(slug)
      if (changedInbox && !refreshed && !resuming && before && item.clean==='true' && seen.has(key)) {
        refreshGuests.add(slug)
        void win.loadURL(origin+'/user/'+slug).catch(()=>refreshGuests.delete(slug))
        continue
      }
      if (!ready.has(slug) && before && changedInbox && incoming) ready.add(slug)
      if (item.direction==='out') seen.add(key)
      guestInfo.set(slug,{name:item.alias,key:incoming?key:''})
      connected++
      collect(item,slug)
    }
    if (data.action === 'observe' && listening) {
      const now = Date.now()
      if (now - lastFanScan > 12000 || changedInbox) {
        lastFanScan = now
        const rows = await chat.webContents.executeJavaScript('(' + fanConversationList.toString() + ')()', true).catch(() => []) as Array<{slug?:string;sortOrder?:number;bizType?:string;unread?:string;title?:string;preview?:string}>
        if (current!==self || !live()) return {status:'接待已停止'}
        if (Array.isArray(rows)) {
          const candidates = rows.filter(r => r && typeof r.slug === 'string' && /^[\w-]{16,128}$/.test(r.slug)
            && r.slug !== profile && !guestsList.includes(r.slug) && (!r.bizType || r.bizType === '1')
            && ((r.unread || '').length > 0 || Number(r.sortOrder || 0) >= listenAt)
            && !/对方回复或关注你之前|请礼貌发言|抖音自律公约|官方运营/.test((r.title || '') + ' ' + (r.preview || '')))
          candidates.sort((a, b) => (a.unread ? 0 : 1) - (b.unread ? 0 : 1) || Number(b.sortOrder || 0) - Number(a.sortOrder || 0))
          const keep = candidates.slice(0, 6).map(c => String(c.slug))
          for (const [slug, w] of [...fans]) {
            if (!keep.includes(slug) || w.isDestroyed()) {
              if (pending?.guest === slug && !w.isDestroyed()) continue
              fans.delete(slug)
              if (!w.isDestroyed()) w.destroy()
            }
          }
          for (const slug of keep) if (!fans.has(slug)) {
            const w = site(current.webContents.session, origin + '/user/' + slug, false)
            w.webContents.setAudioMuted(true)
            fans.set(slug, w)
          }
        }
      }
      const fanSnaps = await Promise.all([...fans].map(async ([slug,win])=>({
        slug,win,item:await inspect(win, ready.has(slug) ? 'read' : 'open')
      })))
      if (current!==self || !live()) return {status:'接待已停止'}
      for (const {slug,win,item} of fanSnaps) {
        if (fans.get(slug)!==win || !item.number || item.number===owner || item.number===service || !item.id) continue
        if (item.direction==='out') { seen.add(hash('fan'+slug+item.id)); ready.add(slug); continue }
        collect(item, slug, 'fan')
      }
    }
    if (notes.list) for(const item of (JSON.parse(notes.list) as Data[]).slice(0,10)) events.push({...item,channel:'comment'})
    for (const item of events) {
      const channel = item.channel
      const guest = item.guest || ''
      const event = hash(channel + guest + item.id)
      if (seen.has(event)) continue
      detected = Date.now()
      if (channel === 'comment') {
        // Notes only list today's interactions. Backend receipts and thread state prevent duplicate replies;
        // never drop or pre-mark comments by listenAt (HH:mm timestamps have zero seconds).
        const shot = await captureCommentVideo(current, item.id)
        if (current !== self || !live()) return {status:'接待已停止'}
        if (shot.gone) continue
        seen.add(event)
        ready.add('comment')
        pending = {channel,id:item.id,event,guest:''}
        console.info('[小X接待] 已识别评论，已读画面，生成回评')
        return {action:'draft',event,service,owner,channel,guest:'',proof:'',media:shot.media,video_text:shot.videoText,message:item.message,status:'已看评论视频，小X正在回评'}
      }
      seen.add(event)
      let media = ''
      if ((channel === 'dm' || channel === 'guest' || channel === 'fan') && item.mediaCount) {
        const source = channel === 'fan' ? fans.get(guest) : channel === 'guest' ? guests.get(guest) : chat
        if (!source) return {status:'来信画面来源未确认'}
        const read = await inspect(source,'media',item.id,item.mediaCount)
        if (current !== self || !live() || !read.media) return {status:read.error || '未取得来信画面'}
        media = read.media
      }
      pending = {channel,id:item.id,event,guest}
      console.info('[小X接待] 已识别来信',channel,'条数',channel==='dm'?item.message.split('\n').length:1,'变化至识别ms',woke ? detected-woke : '未计时')
      const mode = channel==='dm' && data.chat_approval_mode || 'manual'
      console.info('[小X接待] 会话依据', item.source, '审批', mode)
      const proof = item.linked==='true' ? createHmac('sha256', desktopWorkspaceToken)
        .update(['xcagi-inbox-v2',scope,channel,guest,mode,event,hash(media),item.message.trim()].join(':')).digest('hex') : ''
      return {action:'draft',event,service,owner,channel,guest,proof,media,message:item.message,status:'小X正在生成回复'}
    }
    if (refreshOwner) {
      reopening = true
      await reloadProfile(chat, profile)
      return {status:'正在同步本人会话'}
    }
    if (notes.list) ready.add('comment')
    const status = [dm.status,notes.status,commentNotice,'粉丝私信自动回',guests.size ? '仅聊天好友 '+connected+'/'+guests.size : ''].filter(Boolean).join(' · ')
    if (lastStatus !== status) console.info('[小X接待]',status)
    lastStatus = status
    armed = Boolean(dm.id && notes.list)
    return {status, guestInfo:JSON.stringify(Object.fromEntries(guestInfo)), watch:armed ? 'ready' : ''}
  }
  function attach(sender: Electron.WebContents) {
    senders.add(sender)
    void captureAuth(sender.session)
    sender.once('destroyed', () => { senders.delete(sender) })
    sender.ipc.handle('xcagi:reception', async (e, payload: Data): Promise<Data> => {
      if (e.senderFrame !== sender.mainFrame) return { error: '管理窗口已关闭' }
      if (payload?.action === 'follow_approval') {
        const pending = approval
        if (pending && pending.id === payload.id && await captureAuth(sender.session, true))
          pending.resolve(payload.chat_approval_mode || '')
        return {}
      }
      await captureAuth(sender.session)
      return handle(payload || {})
    })
  }
  sharedHost = {
    handle, attach,
    dispose: () => { sharedHost = undefined },
  }
  attach(admin)
  void runToolPoller()
}
