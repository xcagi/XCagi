<script setup lang="ts">
import { onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import { api } from '@/api/core'
import { showAppToast } from '@/composables/useAppToast'
import { useApprovalMode } from '@/composables/useApprovalMode'
import { resolveChatIdentity } from '@/utils/chatStorageKeys'

const primary = ref(false)
const { approvalContext, state } = useApprovalMode()
type Data = Record<string, any>
type ReceptionHost = {
  reception: (data: Record<string, string>) => Promise<Data>
  wechatReception?: (data: Record<string, unknown>) => Promise<Record<string, unknown>>
  wechatEvent?: (cb: (payload: Record<string, unknown>) => void) => () => void
  receptionEvent?: (cb: (payload: Record<string, unknown>) => void) => () => void
}
const bridge = (window.xcagiAdminControl ?? window.xcagiDesktop) as unknown as Partial<ReceptionHost> | undefined
const host: ReceptionHost = {
  reception: bridge?.reception ?? (() => Promise.resolve({ error: '当前桌面端不支持全渠道接待，请重启桌面应用' })),
  wechatReception: bridge?.wechatReception,
  wechatEvent: bridge?.wechatEvent,
  receptionEvent: bridge?.receptionEvent,
}
const panel = ref<HTMLDialogElement>()
const url = ref('')
const guest = ref('')
const guests = ref<string[]>([])
const guestInfo = ref<Record<string,{name:string;key:string}>>({})
const binding = ref('')
function applyReceptionSnapshot(snap: Data) {
  if (!snap || typeof snap !== 'object') return
  if (typeof snap.running === 'boolean') {
    active.value = snap.running || Boolean(snap.listening)
    if (active.value) pending.value = false
  }
  if (typeof snap.status === 'string' && snap.status) status.value = snap.status
  if (snap.guestInfo) {
    try {
      guestInfo.value = typeof snap.guestInfo === 'string' ? JSON.parse(snap.guestInfo) : snap.guestInfo
    } catch { /* 忽略异常缓存 */ }
  }
  if (Array.isArray(snap.guests)) guests.value = snap.guests.map(String)
}
async function resumeFriend(slug:string) {
  const event = guestInfo.value[slug]?.key
  if (!event || !guests.value.includes(slug)) return
  const res = await host.reception({action:'guest_latest',scope:binding.value,guest:slug,event})
  contactStatus.value = res.error || res.status
}
const contactStatus = ref('')
const relation = ref('')
const profileFromUrl = (text: string) => text.trim().match(/^https:\/\/www\.douyin\.com\/user\/([\w-]{16,128})\/?(?:[?#].*)?$/)?.[1]
function readContacts(saved: Data) {
  if (Array.isArray(saved.guests)) guests.value = saved.guests.map(String)
  else if (saved.guests) guests.value = JSON.parse(saved.guests)
}
async function changeContact(remove?: string) {
  const profile = remove || profileFromUrl(guest.value)
  if (!profile && !active.value) { contactStatus.value = '按昵称添加需先开启全渠道接待'; return }
  loading.value = true
  try {
    const saved = await request({ action:'contacts', scope:binding.value, ...(profile
      ? {operation:remove ? 'remove' : 'add', profile}
      : {operation:'add_names', names:guest.value.trim()}) })
    if (saved.error || saved.scope !== binding.value) throw new Error(saved.error || '接待身份已改变')
    readContacts(saved)
    guest.value = ''
    contactStatus.value = saved.detail || (remove ? '已移除' : '已保存，仅接待新私信')
  } catch (e) {
    contactStatus.value = e instanceof Error ? e.message : '未能更新好友'
  } finally {
    loading.value = false
  }
}
const legacy = ref(false)
const loading = ref(false)
const status = ref('接待客来来已绑定的本人和仅聊天好友。常驻接待在桌面主进程运行，离开本页继续接待。')
const active = ref(false)
const pending = ref(false)
let generation = 0
let offReceptionEvent: (() => void) | undefined
const request = (data: Data) => api.post<Data>('/api/desktop/automation/reception', data, { retry: false })
function stopDouyin() {
  generation++
  active.value = loading.value = pending.value = primary.value = false
  status.value = '抖音接待已停止'
  void host.reception({ action: 'stop' })
}
function stop() {
  stopDouyin()
  stopWechat()
  status.value = '已停止全部接待'
}
function detachPanelSubscriptions() {
  // 仅取消面板订阅：抖音与微信循环在桌面主进程常驻，离开或收起面板不停止接待。
  offReceptionEvent?.()
  offReceptionEvent = undefined
  offWechatEvent?.()
  offWechatEvent = undefined
}
function attachPanelSubscriptions() {
  if (offReceptionEvent || !host.receptionEvent) return
  offReceptionEvent = host.receptionEvent((payload) => {
    if (typeof payload.followApproval === 'string') {
      void host.reception({ action: 'follow_approval', id: payload.followApproval, ...approvalContext() })
    } else applyReceptionSnapshot(payload as Data)
  })
  offWechatEvent = host.wechatEvent?.((payload) => applyWechatUpdate(payload as WxRes))
  void host.reception({ action: 'status' }).then(applyReceptionSnapshot).catch(() => undefined)
}
onMounted(attachPanelSubscriptions)
onActivated(attachPanelSubscriptions)
onBeforeUnmount(detachPanelSubscriptions)
onDeactivated(detachPanelSubscriptions)
async function openPanel() {
  attachPanelSubscriptions()
  panel.value?.showModal()
  void loadWechatAllowlist()
  loading.value = true
  status.value = '正在读取客来来绑定…'
  try {
    const saved = await request({ action: 'open' })
    if (saved.error || !saved.scope) throw new Error(saved.error || '未取得接待授权')
    primary.value = saved.authority === 'primary'
    binding.value = saved.scope
    readContacts(saved)
    legacy.value = !saved.profile
    if (!active.value) status.value = saved.profile ? '已从客来来读取接待号与本人主页。' : '旧绑定缺少主页地址，核对成功后将自动保存。'
  } catch (e) {
    if (!active.value) status.value = e instanceof Error ? e.message : '读取客来来失败'
  } finally {
    loading.value = false
  }
}

type WxRes = Record<string, any>
const wechatHost = host.wechatReception as ((d: Record<string, unknown>) => Promise<WxRes>) | undefined
function wxCall(data: Record<string, unknown>): Promise<WxRes> {
  return wechatHost ? wechatHost(data) : Promise.resolve({ error: '当前桌面端不支持微信自动回复，请重启桌面应用' })
}
const wechatActive = ref(false)
const wechatPending = ref(false)
const wechatStatus = ref('只回复下方接待名单里的微信好友或群，直接发送。')
const wechatLogs = ref<string[]>([])
const wechatGroups = ref<string[]>([])
const wechatGroupInput = ref('')
let wxGeneration = 0
let offWechatEvent: (() => void) | undefined
function applyWechatUpdate(payload: WxRes) {
  if (typeof payload.status === 'string') wechatStatus.value = payload.status
  if (typeof payload.running === 'boolean') {
    wechatActive.value = payload.running
    if (!payload.running) wechatPending.value = false
  }
  if (Array.isArray(payload.logs)) wechatLogs.value = payload.logs.map(String)
}
function persistGroups() { void wxCall({ action: 'set_allowlist', list: wechatGroups.value }) }
async function loadWechatAllowlist() {
  const res = await wxCall({ action: 'get_allowlist' })
  if (Array.isArray(res.list)) wechatGroups.value = res.list.map(String)
  applyWechatUpdate(res)
}
function addGroup() {
  const name = wechatGroupInput.value.trim()
  if (!name || wechatGroups.value.includes(name)) return
  wechatGroups.value = [...wechatGroups.value, name]
  wechatGroupInput.value = ''
  persistGroups()
}
function removeGroup(name: string) {
  wechatGroups.value = wechatGroups.value.filter(g => g !== name)
  persistGroups()
}
function stopWechat() {
  wxGeneration++
  wechatActive.value = false
  wechatPending.value = false
  wechatStatus.value = '微信自动回复已停止'
  void wxCall({ action: 'stop' })
}
async function startWechat() {
  if (wechatActive.value || wechatPending.value) return true
  if (!wechatGroups.value.length) {
    wechatStatus.value = '请先添加微信接待名单（好友昵称或群名）'
    showAppToast(wechatStatus.value, 'warning')
    return false
  }
  const id = ++wxGeneration
  wechatPending.value = true
  const res = await wxCall({ action: 'start' })
  if (wxGeneration !== id) return false
  if (res.error) {
    wechatPending.value = false
    wechatStatus.value = String(res.error)
    showAppToast(wechatStatus.value, 'warning')
    return false
  }
  applyWechatUpdate(res)
  wechatActive.value = true
  wechatPending.value = false
  wechatStatus.value = String(res.status || '微信自动回复已开启')
  return true
}
async function startAll() {
  await start()
  await startWechat()
}

async function start() {
  const identity = resolveChatIdentity()
  const id = ++generation
  pending.value = true
  try {
    const config = await request({ action: 'open' })
    const { scope, error, authority, profile: saved } = config
    if (!scope || error) throw new Error(error || '未取得接待授权')
    if (generation !== id) return
    if (identity !== resolveChatIdentity()) throw new Error('登录身份已改变，请重新开启接待')
    readContacts(config)
    binding.value = scope
    const profile = saved || profileFromUrl(url.value)
    if (!profile) {
      pending.value = false
      legacy.value = true
      status.value = '请补充已绑定的本人抖音主页地址'
      return
    }
    const result = await host.reception({ action: 'resident_start', profile, ...approvalContext() })
    if (generation !== id) return
    if (result.error) throw new Error(result.error)
    primary.value = authority === 'primary'
    active.value = true
    pending.value = false
    applyReceptionSnapshot(result)
    status.value = result.status || '抖音常驻接待已开启'
  } catch (e) {
    if (id !== generation) return
    active.value = pending.value = false
    status.value = e instanceof Error ? e.message : '接待启动失败，请查看登录状态'
    showAppToast(status.value, 'warning')
  }
}
</script>

<template>
  <button class="entry" type="button" :aria-pressed="active || wechatActive" :title="wechatActive && !active ? wechatStatus : status" @click="openPanel">{{ active || wechatActive ? '接待中' : '全渠道接待' }}</button>
  <dialog ref="panel" aria-label="小X全渠道接待">
    <strong>小X · 全渠道接待</strong>
    <p v-if="active">{{ primary ? '主管理员' : '管理员' }} · {{ state.enabled && state.mode === 'full' ? '全权限自动' : state.enabled && state.mode === 'auto' ? '自动审批' : '手动审批' }} · 常驻</p>
    <p>L5 起可开启全渠道接待（抖音 + 微信）。抖音接待默认开启，自动回复所有粉丝的私信（不执行任务、不用个人记忆），评论先看视频画面和文案再回评；在主进程常驻，收起面板或离开本页后继续接待，关闭抖音窗口或点击停止才结束。</p>
    <label v-if="legacy && !active">本人抖音主页<input v-model="url" :disabled="active || pending" placeholder="https://www.douyin.com/user/…" /></label>
    <p v-if="primary && active">{{ relation ? relation + '。' : '' }}发送「关注抖音号 账号」或「关注 主页链接」可直接关注。昵称仅查候选，不会发私信。</p>
    <details v-if="!legacy && binding">
      <summary>抖音仅聊天好友 · {{ guests.length }}</summary>
      <p>仅接待新私信，不执行任务，不使用你的个人记忆。也可通过工具 douyin_contacts 查询或按主页链接增删名单。</p>
      <div v-for="slug in guests" :key="slug" class="friend">
        <span :title="slug">{{ guestInfo[slug]?.name || slug }} · {{ slug.slice(-6) }}</span>
        <button v-if="active && guestInfo[slug]?.key" type="button" :aria-label="'补回最新来信 '+guestInfo[slug].name" @click="resumeFriend(slug)">补回最新来信</button>
        <button v-if="primary" type="button" :disabled="loading" @click="changeContact(slug)">移除</button></div>
      <div v-if="primary" class="friend"><input v-model="guest" aria-label="好友昵称或抖音主页" placeholder="关注列表昵称、多个昵称或主页链接" />
        <button type="button" :disabled="loading || !guest.trim()" @click="changeContact()">添加</button></div>
      <span role="status">{{ contactStatus }}</span>
    </details>
    <p role="status">抖音：{{ status }}</p>
    <div class="sep"></div>
    <section>
      <strong>微信自动回复</strong>
      <p>只自动回复下方接待名单里的微信好友或群，不在名单里的会话直接忽略。直接调用小X模型与知识库回复并自动发送。请保持本机微信主窗口可见（勿最小化）；开启期间切换会话时会短暂置前微信窗口。群名建议填写完整群名（不含人数）。</p>
      <div class="friend"><input v-model="wechatGroupInput" aria-label="微信接待名单" placeholder="好友昵称或群名，回车添加" @keyup.enter="addGroup" />
        <button type="button" :disabled="!wechatGroupInput.trim()" @click="addGroup">添加</button></div>
      <div v-for="g in wechatGroups" :key="g" class="friend"><span>{{ g }}</span><button type="button" @click="removeGroup(g)">移除</button></div>
      <p role="status">微信：{{ wechatStatus }}</p>
      <details v-if="wechatLogs.length" class="wx-log"><summary>运行记录 · {{ wechatLogs.length }}</summary><p v-for="(line, idx) in wechatLogs.slice().reverse()" :key="idx">{{ line }}</p></details>
      <button v-if="wechatActive" type="button" @click="stopWechat">仅停止微信</button>
      <button v-else type="button" :disabled="wechatPending" @click="startWechat">仅开启微信</button>
    </section>
    <footer><button type="button" @click="panel?.close()">收起</button>
    <button v-if="active || pending || wechatActive || wechatPending" type="button" @click="stop">停止全渠道接待</button>
    <button v-else type="button" :disabled="loading || wechatPending" @click="startAll">开始全渠道接待</button></footer>
  </dialog>
</template>

<style scoped>
button { cursor:pointer; padding:6px 10px; border-radius:12px; background:var(--xc-color-surface,#fff); color:var(--xc-color-text,#243042); border:1px solid #8884; font-size:12px; white-space:nowrap }
.entry[aria-pressed=true] { color:#067557; background:#e3faf1 }
dialog { margin:auto; width:min(420px,90vw); border:0; border-radius:20px; padding:24px; color:var(--xc-color-text,#243042); background:var(--xc-color-surface,#fff); box-shadow:0 12px 64px #0e223632; font-size:14px; text-align:left; white-space:normal }
dialog::backdrop { background:#13203355 }
p { line-height:1.6; margin:16px 0 }
input { box-sizing:border-box; margin-top:6px; padding:10px; width:100%; border:1px solid #8885; border-radius:10px; color:inherit; background:transparent }
.friend { display:flex; align-items:center; gap:8px; margin-block:6px }
.friend span { overflow-wrap:anywhere; flex:1 }
summary { cursor:pointer }
.sep { border-top:1px solid #8884; margin:14px 0 }
section strong { display:block; margin-bottom:8px }
.wx-log p { margin:4px 0; font-size:12px; opacity:.78; line-height:1.45 }
footer { display:flex; justify-content:flex-end; gap:8px }
footer button:last-child { background:#225ce1; color:white }
</style>
