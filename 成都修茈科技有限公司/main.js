document.addEventListener('DOMContentLoaded', () => {
  const year = document.getElementById('year')
  if (year) year.textContent = String(new Date().getFullYear())

  const demo = document.querySelector('#home-hero-promo[data-src]')
  if (demo) {
    const toggle = document.querySelector('.home-demo-toggle')
    const preview = document.getElementById('home-workspace-preview')
    const status = document.getElementById('home-media-status')
    const openImage = document.querySelector('.home-media-open')
    function showPreview(message = '') {
      const restoreFocus = document.activeElement === demo
      demo.pause()
      demo.hidden = true
      preview.hidden = false
      toggle.textContent = '播放演示'
      toggle.setAttribute('aria-pressed', 'false')
      status.textContent = message
      if (restoreFocus) toggle.focus()
    }
    demo.addEventListener('error', () => showPreview('演示暂时无法播放，可点开工作台原图。'))
    demo.addEventListener('ended', () => showPreview())
    toggle.addEventListener('click', () => {
      if (!demo.hidden) {
        showPreview()
        return
      }
      status.textContent = ''
      preview.hidden = true
      demo.hidden = false
      toggle.textContent = '返回工作台截图'
      toggle.setAttribute('aria-pressed', 'true')
      if (!demo.hasAttribute('src') || demo.error) demo.src = demo.dataset.src
      demo.play().catch((error) => {
        if (!demo.hidden && error.name !== 'AbortError' && error.name !== 'NotAllowedError') {
          showPreview('演示暂时无法播放，可点开工作台原图。')
        }
      })
    })
    // The promo is supplied by the deployment. A source-only build still offers the full screenshot.
    fetch(demo.dataset.src, { method: 'HEAD' }).then((response) => {
      const type = response.headers.get('Content-Type') || ''
      if ((response.ok && /^(video\/|application\/octet-stream)/i.test(type)) ||
          response.status === 405 || response.status === 501) {
        openImage.hidden = true
        toggle.hidden = false
      }
    }).catch(() => {})
  }

  const revealItems = document.querySelectorAll('.reveal')
  const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')
  if ('IntersectionObserver' in window && revealItems.length && !reducedMotion?.matches) {
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) {
            // Animate only when the reader reaches content that began offscreen.
            entry.target.classList.add('reveal-on-entry')
            return
          }
          entry.target.classList.add('visible')
          observer.unobserve(entry.target)
        })
      },
      { threshold: 0 },
    )
    revealItems.forEach((item) => {
      const delay = Number(item.dataset.delay)
      if (delay > 0) item.style.setProperty('--reveal-delay', delay + 'ms')
      observer.observe(item)
    })
  } else {
    revealItems.forEach((item) => item.classList.add('visible'))
  }

  // A single click must reach the document origin, even on very long pages.
  const bindBackToTop = () => {
    const backToTop = document.getElementById('back-to-top')
    if (!backToTop || backToTop.dataset.bound === '1') return
    backToTop.dataset.bound = '1'
    const update = () => backToTop.classList.toggle('visible', window.scrollY > 420)
    update()
    window.addEventListener('scroll', update, { passive: true })
    backToTop.addEventListener('click', (event) => {
      event.preventDefault()
      // Explicit instant overrides the site's CSS scroll-behavior: smooth.
      window.scrollTo({ top: 0, behavior: 'instant' })
      update()
    })
  }
  bindBackToTop()
  document.addEventListener('xcagi:site-chrome-ready', bindBackToTop)

  const form = document.getElementById('contact-form')
  const success = document.getElementById('form-success')
  if (form && form.dataset.intakeWizard === 'true') {
    /* 多步骤需求采集由 contact-intake.js 处理 */
  } else if (form) {
    const apiError = document.getElementById('form-api-error')
    const submitBtn = document.getElementById('submit-btn')

    const rules = {
      name: (value) => {
        const t = value.trim()
        if (!t) return '请输入姓名'
        if (t.length > 128) return '姓名不能超过 128 个字符'
        return ''
      },
      phone: (value) => (value.trim() && !/^1[3-9]\d{9}$/.test(value.trim()) ? '请输入有效的手机号码' : ''),
      email: (value) => {
        const t = value.trim()
        if (!t) return '请输入邮箱'
        if (t.length > 256) return '邮箱过长'
        return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(t) ? '' : '请输入有效的邮箱地址'
      },
      company: (value) => (value.trim().length > 256 ? '公司名称不能超过 256 个字符' : ''),
      message: (value) => {
        const t = value.trim()
        if (!t) return '请输入需求描述'
        if (t.length < 10) return '需求描述至少需要 10 个字符'
        if (t.length > 8000) return '需求描述不能超过 8000 个字符'
        return ''
      },
    }

    function readCookie(name) {
      const parts = `; ${document.cookie}`.split(`; ${name}=`)
      if (parts.length === 2) return parts.pop().split(';').shift() || ''
      return ''
    }

    function formatContactAuditCode(submissionId) {
      const sid = Math.max(0, parseInt(String(submissionId), 10) || 0)
      if (!sid) return ''
      return `XC-${String(sid).padStart(6, '0')}`
    }

    function auditCodeFromSubmitResponse(data) {
      if (!data || typeof data !== 'object') return ''
      const direct = String(data.audit_code || data.auditCode || '').trim()
      if (direct) return direct
      return formatContactAuditCode(data.id)
    }

    function formatApiDetail(data) {
      if (!data || data.detail == null) return ''
      const d = data.detail
      if (typeof d === 'string') return d
      if (Array.isArray(d)) {
        return d.map((x) => (x && typeof x === 'object' && x.msg ? x.msg : String(x))).join('；')
      }
      return String(d)
    }

    function validateField(name) {
      const input = form.elements[name]
      const errorNode = document.getElementById(`${name}-error`)
      if (!input || !rules[name]) return true
      const message = rules[name](input.value || '')
      if (errorNode) errorNode.textContent = message
      return !message
    }

    Object.keys(rules).forEach((name) => {
      const input = form.elements[name]
      if (!input) return
      input.addEventListener('blur', () => validateField(name))
      input.addEventListener('input', () => validateField(name))
    })

    fetch('/api/health', { credentials: 'same-origin' }).catch(() => {})

    form.addEventListener('submit', async (event) => {
      event.preventDefault()
      if (apiError) apiError.textContent = ''
      if (success) success.classList.remove('visible')

      const ok = Object.keys(rules).every(validateField)
      if (!ok) return

      if (submitBtn) submitBtn.disabled = true
      try {
        await fetch('/api/health', { credentials: 'same-origin', method: 'GET' })

        const csrf = readCookie('csrf_token')
        if (!csrf) {
          if (apiError) {
            apiError.textContent = '无法获取安全令牌（请确认已启用 ModStore 且使用同源访问），请刷新页面后重试。'
          }
          return
        }

        const payload = {
          name: form.elements.name.value.trim(),
          email: form.elements.email.value.trim(),
          phone: (form.elements.phone.value || '').trim(),
          company: (form.elements.company.value || '').trim(),
          message: form.elements.message.value.trim(),
          source: 'contact',
        }

        const res = await fetch('/api/public/contact', {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': csrf,
          },
          body: JSON.stringify(payload),
        })

        if (res.ok) {
          let auditCode = ''
          try {
            const data = await res.json()
            auditCode = auditCodeFromSubmitResponse(data)
          } catch {
            /* ignore */
          }
          if (success) {
            success.removeAttribute('hidden')
            if (auditCode) {
              success.textContent = `提交成功。您的需求审核码为 ${auditCode}，请保存以便查询进度。`
            } else {
              success.textContent = '提交成功。我们已收到您的需求；若未显示审核码，请刷新后重试或联系客服。'
            }
            success.classList.add('visible')
          }
          form.reset()
          return
        }

        let msg = '提交失败，请稍后重试。'
        if (res.status === 429) msg = '提交过于频繁，请稍后再试。'
        else if (res.status === 403) msg = '安全校验失败，请刷新页面后重试。'
        else if (res.status === 502) msg = '服务暂时不可用，请稍后重试。'
        try {
          const data = await res.json()
          const d = formatApiDetail(data)
          if (d) msg = d
        } catch {
          /* ignore */
        }
        if (apiError) apiError.textContent = msg
      } catch {
        if (apiError) apiError.textContent = '网络错误，请检查连接后重试。'
      } finally {
        if (submitBtn) submitBtn.disabled = false
      }
    })
  }
})

/** 官网 AI 管家（/market/ 内由 Vue 应用自带） */
function bootCorpButler() {
  if (/^\/market(\/|$)/.test(window.location.pathname)) return
  loadCorpButler()
}

function loadCorpButler() {
  let root = document.getElementById('xc-corp-butler-root')
  if (!root) {
    root = document.createElement('div')
    root.id = 'xc-corp-butler-root'
    document.body.appendChild(root)
  }
  const ver = '20261208advisor2'
  const wantCss = `/corp-butler/corp-butler.css?v=${ver}`
  const wantJs = `/corp-butler/corp-butler.js?v=${ver}`
  const existingCss = document.querySelector('link[data-xc-corp-butler-css]')
  if (!existingCss) {
    const css = document.createElement('link')
    css.rel = 'stylesheet'
    css.href = wantCss
    css.setAttribute('data-xc-corp-butler-css', '1')
    document.head.appendChild(css)
  }
  const existingJs = document.querySelector('script[data-xc-corp-butler-js]')
  // An explicit page bundle may already be running when DOMContentLoaded fires.
  if (existingJs) return
  const script = document.createElement('script')
  script.type = 'module'
  script.src = wantJs
  script.setAttribute('data-xc-corp-butler-js', '1')
  script.addEventListener('error', () => {
    console.warn('[xc-corp-butler] 脚本加载失败，请强制刷新页面')
  })
  document.body.appendChild(script)
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootCorpButler)
} else {
  bootCorpButler()
}

// Presentation only; order and benefit eligibility stay server-side.
function launchCampaignWindow(campaign, now) {
  if (!campaign || campaign.enabled !== true || !Array.isArray(campaign.benefits) ||
      !campaign.benefits.length || !campaign.benefits.every(item => typeof item === 'string' && item.trim())) return null
  const timestamp = value => typeof value === 'string' && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? Date.parse(value) : NaN
  const start = timestamp(campaign.starts_at)
  const end = timestamp(campaign.ends_at)
  if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end ||
      now < start || now >= end) return null
  const seconds = Math.ceil((end - now) / 1000)
  const pad = n => String(n).padStart(2, '0')
  return Math.floor(seconds / 86400) + ' 天 : ' + pad(Math.floor(seconds / 3600) % 24) + ' 时 : ' +
    pad(Math.floor(seconds / 60) % 60) + ' 分 : ' + pad(seconds % 60) + ' 秒'
}

document.addEventListener('DOMContentLoaded', async () => {
  const panels = document.querySelectorAll('[data-launch-campaign]')
  if (!panels.length) return
  try {
    const response = await fetch('/site/data/public-site.json', { credentials: 'same-origin', cache: 'no-cache' })
    if (!response.ok) return
    const data = await response.json()
    const campaign = data?.pricing?.commercial_terms?.launch_campaign
    if (!campaign || campaign.enabled !== true) return
    let timer
    function update() {
      const remaining = launchCampaignWindow(campaign, Date.now())
      for (const panel of panels) {
        panel.hidden = remaining === null
        if (remaining !== null) {
          panel.querySelector('[data-launch-benefits]').textContent = campaign.benefits.join(' · ')
          const clock = panel.querySelector('[data-launch-clock]')
          if (clock.textContent !== remaining) {
            clock.textContent = remaining
            if (clock.animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
              clock.animate([{ opacity: .65, transform: 'translateY(2px)' }, { opacity: 1, transform: 'translateY(0)' }], { duration: 200 })
            }
          }
        }
      }
      if (Date.now() >= Date.parse(campaign.ends_at)) stop()
    }
    function stop() { window.clearInterval(timer) }
    function start() { stop(); timer = window.setInterval(update, 1000); update() }
    window.addEventListener('pagehide', stop)
    window.addEventListener('pageshow', start)
    start()
  } catch {
    // No verified campaign data: never show a fabricated countdown.
  }
})
