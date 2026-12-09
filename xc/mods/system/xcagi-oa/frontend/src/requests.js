import { button, el, field, kinds } from './fields'

const statuses = { pending: '待审批', in_progress: '审批中', approved: '已通过', rejected: '已驳回', withdrawn: '已撤回', cancelled: '已取消' }
const actions = { submit: '提交', approve: '通过', reject: '驳回', withdraw: '撤回', cancel: '取消' }
const pageSize = 20

function dateTime(value) {
  if (!value) return ''
  const parsed = new Date(value)
  return isNaN(parsed.getTime()) ? value : parsed.toLocaleString('zh-CN', { hour12: false })
}

function recordDetail(row) {
  const detail = el('section', undefined, 'oa-detail')
  detail.append(el('h3', row.title))
  const facts = el('dl')
  function fact(label, value) {
    if (value != null && value !== '') facts.append(el('dt', label), el('dd', value))
  }
  fact('申请编号', row.request_no)
  fact('状态', statuses[row.status] || row.status)
  fact('审批流程', row.flow_name)
  fact('申请人', row.applicant_name || (row.applicant_id && '用户 ' + row.applicant_id))
  fact('提交时间', dateTime(row.submitted_at))
  for (const [key, label] of kinds[row.business_type]?.fields || []) fact(label, row.business_data?.[key])
  fact('事由', row.description)
  detail.append(facts, el('h4', '审批记录'))
  const history = el('ol')
  for (const record of row.records || []) {
    history.append(el('li', [dateTime(record.action_time), record.approver_name, actions[record.action] || record.action, record.reject_reason || record.opinion].filter(Boolean).join(' · ')))
  }
  detail.append(history.childElementCount ? history : el('p', '暂无审批操作记录。'))
  return detail
}

export function requestsPanel(request, queue) {
  const root = el('section', undefined, 'oa-panel')
  const header = el('div', undefined, 'oa-header')
  const list = el('div')
  const detail = el('div')
  const status = el('p')
  status.setAttribute('role', 'status')
  const heading = { pending: '待我审批', initiated: '我的申请', reviewed: '我已审批' }[queue]
  let page = 1, loadSeq = 0, detailSeq = 0
  header.append(el('h2', heading), button('刷新列表', () => refresh()))
  root.append(header, status, list, detail)

  async function openDetail(id) {
    const seq = ++detailSeq
    detail.replaceChildren(el('p', '正在读取申请详情…'))
    try {
      const { data: row } = await request('/requests/' + id)
      if (seq !== detailSeq) return
      const view = recordDetail(row)
      detail.replaceChildren(view)
      if (row.can_approve || row.can_withdraw) {
        const form = el('form')
        const controls = el('fieldset')
        const opinion = el('textarea')
        if (row.can_approve) {
          Object.assign(opinion, { rows: 2, maxLength: 2000, name: 'opinion' })
          field(controls, '审批意见（驳回时必填）', opinion)
          opinion.oninput = () => opinion.setCustomValidity('')
        }
        const buttons = el('div', undefined, 'oa-actions')
        const feedback = el('p')
        feedback.setAttribute('role', 'status')
        let saving = false
        async function decide(action) {
          if (saving) return
          const comment = opinion.value.trim()
          if (action === 'reject' && !comment) {
            opinion.setCustomValidity('请填写驳回原因。')
            opinion.reportValidity()
            return
          }
          controls.disabled = saving = true
          feedback.textContent = '正在办理…'
          try {
            const body = action === 'approve' ? { opinion: comment } : action === 'reject' ? { reason: comment } : {}
            await request('/requests/' + row.id + '/' + action, body)
            if (seq === detailSeq) {
              status.textContent = '已' + actions[action] + '申请。'
              await refresh(true)
            }
          } catch (error) {
            if (seq === detailSeq) feedback.textContent = error.message
          } finally { controls.disabled = saving = false }
        }
        if (row.can_approve) buttons.append(button('同意申请', () => decide('approve'), 'oa-primary'), button('驳回申请', () => decide('reject')))
        if (row.can_withdraw) buttons.append(button('撤回申请', () => decide('withdraw')))
        controls.append(buttons, feedback)
        form.onsubmit = event => event.preventDefault()
        form.append(controls)
        view.append(form)
      }
    } catch (error) {
      if (seq === detailSeq) detail.replaceChildren(error.message + ' ', button('重新读取详情', () => openDetail(id)))
    }
  }

  async function refresh(keepStatus = false) {
    const seq = ++loadSeq
    ++detailSeq
    detail.replaceChildren()
    list.replaceChildren(el('p', '正在读取申请…'))
    if (!keepStatus) status.textContent = ''
    try {
      const result = await request('/requests?queue=' + queue + '&page=' + page + '&page_size=' + pageSize)
      if (seq !== loadSeq) return
      const total = result.pagination.total
      const pages = Math.max(1, Math.ceil(total / pageSize))
      if (page > pages) { page = pages; return refresh(keepStatus) }
      list.replaceChildren()
      const rows = el('ul', undefined, 'oa-list')
      for (const item of result.data) {
        const line = el('li')
        const title = button(item.title, () => openDetail(item.id), 'oa-record')
        const meta = [kinds[item.business_type]?.label, item.applicant_name, dateTime(item.submitted_at)].filter(Boolean).join(' · ')
        title.append(el('small', meta))
        line.append(title, el('span', statuses[item.status] || item.status, 'oa-status'))
        rows.append(line)
      }
      list.append(rows.childElementCount ? rows : el('p', { pending: '当前没有待你审批的申请。', initiated: '尚未发起 OA 申请。', reviewed: '暂无已办理的申请。' }[queue]))
      if (pages > 1) {
        const controls = el('div', undefined, 'oa-actions')
        const prev = button('上一页', () => { page--; void refresh() })
        const next = button('下一页', () => { page++; void refresh() })
        prev.disabled = page <= 1
        next.disabled = page >= pages
        controls.append(prev, el('span', page + ' / ' + pages), next)
        list.append(controls)
      }
    } catch (error) {
      if (seq === loadSeq) list.replaceChildren(error.message + ' ', button('重试', () => refresh()))
    }
  }

  return { root, refresh, openDetail }
}
