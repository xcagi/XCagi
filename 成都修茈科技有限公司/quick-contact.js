document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('quick-contact-form')
  if (!form) return
  const error = document.getElementById('quick-contact-error')
  const success = document.getElementById('quick-contact-success')
  const submit = form.querySelector('button[type="submit"]')
  const consent = form.querySelector('input[type="checkbox"]')
  const csrfToken = () => document.cookie.split('; ').find(part => part.startsWith('csrf_token='))?.slice(11) || ''
  const sessionReady = fetch('/api/health', { credentials: 'same-origin' }).catch(() => null)

  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (submit.disabled || form.hidden || !form.reportValidity() || !consent.checked) return
    const values = new FormData(form)
    submit.disabled = true
    error.textContent = ''
    try {
      if (!csrfToken()) await sessionReady
      if (!csrfToken()) throw new Error('页面会话尚未建立，请刷新后重试。')
      const payload = {
        name: String(values.get('name') || '').trim(),
        email: String(values.get('email') || '').trim(),
        message: String(values.get('message') || '').trim(),
        source: 'solutions',
        privacy_agreed: consent.checked,
        privacy_version: '2026-06-20',
        privacy_url: '/privacy.html',
      }
      const query = new URLSearchParams(location.search)
      const uid = Number(query.get('cs_uid'))
      const token = (query.get('cs_t') || '').trim()
      if (Number.isSafeInteger(uid) && uid > 0 && token) {
        payload.cs_uid = uid
        payload.cs_t = token
      }
      payload.request_id = await solutionContactRequestId('callback', payload)
      const response = await fetch('/api/public/contact', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
        body: JSON.stringify(payload),
      })
      const data = await response.json().catch(() => null)
      if (!response.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : '提交失败，请稍后重试。')
      showSolutionContactReceipt(success, data)
      form.hidden = true
    } catch (cause) {
      error.textContent = cause instanceof Error ? cause.message : '连接中断，请重新提交以核对原需求。'
    } finally {
      submit.disabled = false
    }
  })
})
