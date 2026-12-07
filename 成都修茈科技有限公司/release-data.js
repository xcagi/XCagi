/* Shared read-only projection of release-managed pointers; never infer publication from history. */
;(function (root) {
  'use strict'
  var origin = 'https://xiu-ci.com'
  var versionPattern = /^\d+(?:\.\d+){2,3}$/
  var commitPattern = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i
  function fetchJson(url) {
    var controller = new AbortController()
    var timer
    var timeout = new Promise(function (resolve) {
      timer = root.setTimeout(function () {
        resolve(null)
        controller.abort()
      }, 10000)
    })
    var request = Promise.resolve().then(function () {
      return fetch(url, { cache: 'no-store', signal: controller.signal })
    }).then(function (response) {
      return response.ok && (response.headers.get('content-type') || '').includes('json') ? response.json() : null
    }).catch(function () { return null })
    return Promise.race([request, timeout]).finally(function () { root.clearTimeout(timer) })
  }
  // The existing public release pointers are the only source of download availability.
  function readSnapshot() {
    return Promise.all([
      fetchJson('/download-release.json').then(function (pointer) {
        var url = manifestUrl(pointer)
        return Promise.resolve(url ? fetchJson(url) : null).then(function (manifest) {
          return { pointer: pointer, manifest: manifest }
        })
      }),
      fetchJson('/download-windows-hotfix.json')
    ]).then(function (results) {
      return { pointer: results[0].pointer, manifest: results[0].manifest, windowsHotfix: results[1] }
    })
  }
  var stopWatching = function () {}
  function watch(onSnapshot, reader) {
    reader = reader || readSnapshot
    stopWatching()
    var stopped = false
    var inFlight = false
    function refresh() {
      if (stopped || inFlight) return
      inFlight = true
      return reader().then(function (snapshot) {
        if (!stopped) return onSnapshot(snapshot)
      }).finally(function () { inFlight = false })
    }
    function visibleRefresh() {
      if (!root.document.hidden) refresh()
    }
    var interval = root.setInterval(visibleRefresh, 60000)
    root.addEventListener('focus', refresh)
    root.addEventListener('online', refresh)
    root.addEventListener('pageshow', refresh)
    root.document.addEventListener('visibilitychange', visibleRefresh)
    stopWatching = function () {
      stopped = true
      root.clearInterval(interval)
      root.removeEventListener('focus', refresh)
      root.removeEventListener('online', refresh)
      root.removeEventListener('pageshow', refresh)
      root.document.removeEventListener('visibilitychange', visibleRefresh)
    }
    return refresh()
  }
  function history(rows) {
    var seen = new Set()
    return (Array.isArray(rows) ? rows : []).filter(function (row) {
      if (!row || typeof row.version !== 'string' || !row.version.trim()) return false
      var key = String(row.product || 'XCAGI') + ':' + row.version.trim().replace(/^v/, '')
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
  }
  var groups = {
    '新增':'新增能力', '优化':'体验提升', '架构':'核心架构', '修复':'可靠性提升',
    '安全':'安全与权限', '移除':'精简优化', '交付':'多端体验', '历史':'产品进展'
  }
  // Keep the shared release projection untouched. This page only displays
  // product-facing excerpts and never determines availability or promotion.
  var internal = /(?:候选构建|未签名|未验收|待核[对验实]|待对账|待全端|待完成|签名|公证|签约级|制品|校验值|校验信息|SHA[\s_-]?\d*|git_sha|build.info|versionName|versionCode|AppScope|VERSION\.md|manifest|download.release|release_ready|CI(?:\b|门禁)|pytest|Flake8|Bandit|Safety|mypy|OpenAPI|GitHub|PR\s*#|Issue\s*#|#\d+|https?:\/\/|(?:^|[\s：:])\/[a-z][\w/-]*|[a-f0-9]{40,64}|[<>]|主干合入|构建入口|构建号|构建记录|构建候选|工具链版本|原包|回执|验收证据|交付记录|相关客户|太阳鸟|sunbird|CHANGELOG|部署到生产|仅供管理员|手动下载|覆盖安装|验收待|待签名|暂未推送|仍停留在|继续使用已验收|构建过程|构建记录)/i
  function publicTitle(release, notes) {
    if (release.publication_state === 'candidate' || release.publication_state === 'accepted') {
      if (!notes.size) return '版本记录'
      var title = typeof release.title === 'string' ? release.title : ''
      // A platform-specific historical title identifies the work, not release readiness.
      if (/^HarmonyOS ARM64/.test(title)) return notes.has('架构') ? '鸿蒙端架构统一' : '鸿蒙端适配进展'
      return '产品能力升级'
    }
    var title = typeof release.title === 'string' ? release.title.trim() : ''
    title = title.replace(/验证版本$/, '验证').replace(/与 CI /, '与系统').replace(/认证、异步、锁与系统全面硬化/, '认证、异步与并发可靠性')
    return title && !internal.test(title) ? title : '功能与体验更新'
  }
  function stateLabel(release) {
    if (release.kind === 'milestone') return '历史里程碑'
    if (release.publication_state === 'published') return '正式发布'
    if (release.publication_state === 'candidate' || release.publication_state === 'accepted') return ''
    return '历史演进'
  }
  function productNotes(release) {
    var result = new Map()
    var candidate = release.kind !== 'milestone' && ['candidate','accepted'].includes(release.publication_state)
    if (release.publication_state === 'withdrawn') return result
    ;(Array.isArray(release.notes) ? release.notes : []).forEach(function (raw) {
      if (typeof raw !== 'string') return
      var match = /^(新增|优化|修复|安全|架构|移除|交付)：(.+)$/.exec(raw.trim())
      // New daily candidates require explicitly authored product categories.
      // Old milestones predate that contract, so keep only clean legacy excerpts.
      if (!match && candidate) return
      var note = match ? match[2] : raw.trim()
      var category = match ? match[1] : (/架构|分层|总线|统一登录|单轨|数据库迁移|分布式锁|队列机制|同一业务代码|接口开始拆分/.test(note) ? '架构' : '历史')
      var parts = note.split(/[；;。]+/).map(function (part) {
        return part.trim().replace(/^主线 CHANGELOG 记载本版发布[：:]/, '')
          .replace(/业务回执/g, '业务结果确认')
          .replace(/相关客户已授权客户/g, '受影响的授权客户')
          .replace(/相关客户账号/g, '相关行业账号')
          .replace(/bundle 替换/g, '安装包替换')
          .replace(/OTA/g, '在线更新')
          .replace(/FastAPI Depends 统一登录/g, '统一登录')
          .replace(/与 ProductionLineOrchestrator/g, '与生产线调度')
          .replace(/伙伴生态 B1–B5 正式落编/g, '伙伴生态纳入统一管理')
      }).filter(function (part) {
        return part && !internal.test(part) && !/^(?:本条|此条|以上为|不代表|不据此|对外正式版本|当前未|历史来源)/.test(part)
      })
      if (!parts.length) return
      var copy = parts.join('；') + '。'
      if (!result.has(category)) result.set(category, [])
      var list = result.get(category)
      if (!list.includes(copy)) list.push(copy)
    })
    return result
  }
  function escapeText(value) {
    return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  }
  function productHistory(rows) {
    var records = history(rows).filter(function (release) {
      return /^\d+(?:\.(?:\d+|x)){1,3}$/i.test(release.version) && release.publication_state !== 'withdrawn'
    })
    var latest = ''
    var cards = records.map(function (release, index) {
      var date = /^\d{4}-\d{2}-\d{2}$/.test(release.date || '') ? release.date : ''
      var version = 'v' + release.version
      if (!latest && date) latest = version + ' · ' + date
      var notes = productNotes(release)
      var state = stateLabel(release)
      var sections = Object.keys(groups).filter(function (key) { return notes.has(key) }).map(function (key) {
        var items = notes.get(key).map(function (note) { return '<li>' + escapeText(note) + '</li>' })
        return '<section class="note-group"><h4>' + groups[key] + '</h4><ul class="note-list">' + items.join('') + '</ul></section>'
      })
      return '<li' + (index === 0 ? ' class="featured"' : '') + '><div class="history-meta">' +
        (date ? '<time datetime="' + date + '">' + date + '</time>' : '') +
        '<span class="version-number">' + version + '</span>' +
        (state ? '<span class="version-state">' + state + '</span>' : '') +
        '</div><article class="release-card"><h3>' + escapeText(publicTitle(release, notes)) + '</h3>' +
        (sections.length ? '<div class="note-groups">' + sections.join('') + '</div>' :
          '<p class="version-state">暂无已整理的产品功能说明。</p>') + '</article></li>'
    })
    return { cards: cards.join('\n'), latest: latest }
  }
  function manifestUrl(pointer) {
    if (!pointer || !versionPattern.test(pointer.download_version || '')) return ''
    var base = pointer.release_root || pointer.cos_base_url || origin + '/xcagi-v' + pointer.download_version
    var url = pointer.manifest_url || (typeof base === 'string' ? base.replace(/\/$/, '') + '/manifest.json' : '')
    return typeof url === 'string' && url.startsWith(origin + '/') ? url : ''
  }
  function view(pointer, manifest, hotfix) {
    pointer = pointer || {}
    var version = versionPattern.test(pointer.download_version || '') && (!pointer.version_lock || pointer.version_lock === pointer.download_version) ? pointer.download_version : ''
    var androidVersion = versionPattern.test(pointer.android_version || '') ? pointer.android_version : ''
    var base = origin + '/xcagi-v' + version
    function filename(platform, arch) {
      if (platform === 'android') return 'XCAGI-Enterprise-Android-' + androidVersion + '.apk'
      if (platform === 'ios') return 'XCAGI-Enterprise-iOS-' + version + '.ipa'
      if (platform === 'harmony') return 'XCAGI-Enterprise-HarmonyOS-' + version + '.hap'
      if (platform === 'mac') return 'XCAGI-Enterprise-' + version + '-mac-' + arch + '.dmg'
      return 'XCAGI-Enterprise-Setup-' + version + '-x64.exe'
    }
    function intact(artifact) {
      return artifact && /^[a-f0-9]{64}$/i.test(artifact.sha256 || '') && Number.isSafeInteger(artifact.size) && artifact.size > 0
    }
    function interim() {
      var artifact = hotfix && hotfix.artifact
      var testRelease = hotfix && hotfix.release && hotfix.release.test_only === true
      var disclosed = testRelease && hotfix.release.version === hotfix.version && Array.isArray(hotfix.release.notes) && hotfix.release.notes.length && hotfix.release.notes.every(function (note) { return typeof note === 'string' && note.trim() })
      if (!intact(artifact) || hotfix.schema !== 'xcagi.windows_interim_release/v1' || !versionPattern.test(hotfix.version || '') ||
        (testRelease ? !disclosed : !version || hotfix.version !== version)) return null
      var base = origin + '/xcagi-v' + hotfix.version
      var status = hotfix.signature_status
      var name = 'XCAGI-Enterprise-Setup-' + hotfix.version + '-x64-' + status + '.exe'
      var accepted = status === 'unsigned' && hotfix.risk_acceptance && Date.parse(hotfix.risk_acceptance.expires_at) > Date.now()
      if (hotfix.download_allowed !== true || hotfix.stable_auto_update !== false || (status !== 'signed' && !accepted) ||
        !commitPattern.test(hotfix.git_sha || '') || artifact.platform !== 'windows' || artifact.arch !== 'x64' || artifact.filename !== name ||
        artifact.url !== base + '/enterprise/' + hotfix.git_sha + '/' + artifact.sha256 + '/' + name) return null
      return hotfix
    }
    function entry(platform, arch) {
      var sku = manifest && manifest.channels && manifest.channels.official_download && manifest.channels.official_download.enterprise
      if (!version || !sku || manifest.schema !== 'xcagi.download_manifest/v1' || pointer.release_ready !== true || manifest.release_ready !== true ||
        manifest.version !== version || !commitPattern.test(pointer.git_sha || '') || manifest.git_sha !== pointer.git_sha ||
        !pointer.release_id || manifest.release_id !== pointer.release_id) return null
      var name = filename(platform, arch)
      var artifact = platform === 'mac' ? (Array.isArray(sku.mac) ? sku.mac : []).find(function (row) { return row && row.filename === name }) : sku[platform]
      var validUrl = artifact && (artifact.url === base + '/enterprise/' + name || (platform === 'mac' &&
        artifact.url === base + '/builds/' + pointer.git_sha + '/enterprise/' + name))
      return intact(artifact) && artifact.filename === name && validUrl && (platform !== 'android' || androidVersion) &&
        (!artifact.arch || artifact.arch === (platform === 'mac' ? arch : platform === 'win' ? 'x64' : artifact.arch)) ? artifact : null
    }
    function platform(platform, arch) {
      var temporary = platform === 'win' ? interim() : null
      var artifact = temporary ? temporary.artifact : entry(platform, arch)
      return { artifact: artifact, version: temporary ? temporary.version : platform === 'android' ? androidVersion : version,
        channel: platform === 'android' ? 'APK 下载' : platform === 'ios' ? 'App Store 通道' : platform === 'harmony' ? '鸿蒙签名包' : temporary ? (temporary.release && temporary.release.test_only ? '测试版·手动下载·不进入自动更新' : '临时手动下载·不进入自动更新') : '手动下载·自动更新状态未核实',
        status: artifact ? '可下载' : '未开放（制品清单缺失、未就绪或身份不一致）', temporary: temporary }
    }
    return { version: version, androidVersion: androidVersion, filename: filename, entry: entry, interim: interim, platform: platform }
  }
  function downloadSummary(snapshot) {
    var current = view(snapshot.pointer, snapshot.manifest, snapshot.windowsHotfix)
    var platforms = [['win', 'x64', 'Windows'], ['mac', 'arm64', 'macOS Apple Silicon'], ['mac', 'x64', 'macOS Intel'],
      ['android', '', 'Android'], ['ios', '', 'iOS'], ['harmony', '', 'HarmonyOS']]
    var available = platforms.map(function (row) {
      var result = current.platform(row[0], row[1])
      return result.artifact ? row[2] + ' v' + result.version + (result.temporary ? '（临时包）' : '') : ''
    }).filter(Boolean).join(' / ')
    // Persist display text only. Each download still requires this request's validated artifact.
    var key = 'xcagi.public-download-summary.v2'
    var previous = ''
    try {
      root.localStorage.removeItem('xcagi.public-download-summary.v1')
      if (available) root.localStorage.setItem(key, new Date().toISOString() + '|' + available)
      else if (snapshot.pointer && (snapshot.pointer.release_ready === false || snapshot.manifest)) {
        root.localStorage.removeItem(key)
      } else {
        var saved = root.localStorage.getItem(key) || ''
        var parts = saved.split('|')
        if (parts.length === 2 && parts[1].length <= 300 && /^\d{4}-\d{2}-\d{2}T/.test(parts[0]) && Number.isFinite(Date.parse(parts[0]))) {
          previous = '上次核验（' + new Date(parts[0]).toLocaleString('zh-CN') + '）：' + parts[1]
        }
      }
    } catch { /* Storage may be disabled in private browsing. */ }
    return { available: available, previous: previous }
  }
  root.XCReleaseData = { fetchJson: fetchJson, history: history, productHistory: productHistory, manifestUrl: manifestUrl, view: view,
    readSnapshot: readSnapshot, downloadSummary: downloadSummary, watch: watch, stopWatching: function () { stopWatching() } }
})(typeof window === 'undefined' ? globalThis : window)
