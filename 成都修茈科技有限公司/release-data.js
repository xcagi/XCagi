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
        channel: platform === 'android' ? '实验版·非签约级' : platform === 'ios' ? 'App Store 通道' : platform === 'harmony' ? '鸿蒙签名包' : temporary ? (temporary.release && temporary.release.test_only ? '测试版·手动下载·不进入自动更新' : '临时手动下载·不进入自动更新') : '手动下载·自动更新状态未核实',
        status: artifact ? '可下载' : '未开放（制品清单缺失、未就绪或身份不一致）', temporary: temporary }
    }
    return { version: version, androidVersion: androidVersion, filename: filename, entry: entry, interim: interim, platform: platform }
  }
  root.XCReleaseData = { fetchJson: fetchJson, history: history, manifestUrl: manifestUrl, view: view,
    readSnapshot: readSnapshot, watch: watch, stopWatching: function () { stopWatching() } }
})(typeof window === 'undefined' ? globalThis : window)
