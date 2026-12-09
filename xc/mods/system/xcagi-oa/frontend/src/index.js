import { el, button } from './fields'
import { composer } from './compose'
import { requestsPanel } from './requests'
import './workspace.css'

export function mount(element, sdk) {
  const style = el('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const root = el('div', undefined, 'oa-workspace')
  const nav = el('nav')
  nav.setAttribute('aria-label', '办公业务')
  const receipt = el('p', undefined, 'oa-receipt')
  receipt.setAttribute('role', 'status')
  const body = el('div')
  root.append(el('h1', 'OA 办公自动化'), nav, receipt, body)
  element.replaceChildren(root)
  let active = true

  async function request(path, payload, method = 'POST') {
    let response
    try {
      response = await sdk.request(path, payload === undefined ? undefined : {
        method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      })
    } catch {
      throw Error(payload ? '暂未收到办理回执。请刷新列表核对，原申请可以重试。' : '网络暂不可用，请重试。')
    }
    const result = await response.json().catch(() => null)
    if (!active || sdk.signal.aborted) throw Error('登录会话已变更，请重新进入工作台。')
    if (!response.ok || result?.success !== true) {
      if (result?.reconciliation_required && typeof result.request_no === 'string') {
        throw Error('提交结果待核对。请在“我的申请”中核对申请编号 ' + result.request_no + '。')
      }
      if (response.status === 422 && Array.isArray(result?.detail)) throw Error('表单内容未通过校验，请核对所填日期、数值和文本。')
      const message = result?.message || result?.detail
      throw Error(response.status < 500 && typeof message === 'string' ? message :
        (payload ? '暂未收到有效回执，请刷新列表核对。' : '读取失败，请稍后重试。'))
    }
    return result
  }

  const initiated = requestsPanel(request, 'initiated')
  const pending = requestsPanel(request, 'pending')
  const form = composer(request, data => {
    if (!active) return
    receipt.replaceChildren('已提交申请 ' + data.request_no + '　', button('查看已提交申请', async () => {
      await show('initiated')
      if (active && current === 'initiated') await initiated.openDetail(data.id)
    }))
  })
  const pages = {
    compose: { title: '发起申请', root: form },
    initiated: { title: '我的申请', ...initiated },
    pending: { title: '待我审批', ...pending },
    reviewed: { title: '我已审批', ...requestsPanel(request, 'reviewed') },
  }
  let current
  function show(key) {
    current = key
    for (const [id, page] of Object.entries(pages)) {
      if (id === key) page.button.setAttribute('aria-current', 'page')
      else page.button.removeAttribute('aria-current')
    }
    body.replaceChildren(pages[key].root)
    return pages[key].refresh?.()
  }
  for (const [key, page] of Object.entries(pages)) {
    page.button = button(page.title, () => show(key))
    nav.append(page.button)
  }
  show('compose')
  return () => { active = false; style.remove(); element.replaceChildren() }
}
