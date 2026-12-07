import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { strict as assert } from 'node:assert'

// The three byte-for-byte public records already have permanent URLs. Keep
// their exact reviewed blobs pinned; changes to disclosure require review.
const site = fileURLToPath(new URL('../', import.meta.url))
const evidence = join(site, '../xc/docs/evidence/e2e')
const windows = join(evidence, 'windows-final-candidate-83939363')
const publicRuns = [
  ['windows-delivery-clean.json', '7c44b8ae9dc589d0b73a29e2147ee48b2525821e'],
  ['windows-delivery-upgrade.json', '60aa9ac2d4cf4add8126f86fc133b6154346dec6'],
  ['windows-delivery-receipt.json', '3d616db1cfdb8e00bdd3f68cedb424ad74af21d8'],
]

function publicDownloads(report) {
  if (report.result !== 'PASS' || report.serverPackageHashes !== 'PASS' ||
      report.anonymousPublicFullFileDownloads !== 'PASS' || !/^\d+(?:\.\d+){2,3}$/.test(report.version) ||
      !/^\d{4}-\d{2}-\d{2}T/.test(report.issuedAt)) throw new Error('Missing public download verification')
  const platforms = { windowsX64: 'Windows x64', macArm64: 'macOS Apple Silicon' }
  const artifacts = report.artifacts.map(a => {
    if (!platforms[a.platform] || a.version !== report.version || a.result !== 'PASS' ||
        !/^XCAGI-[A-Za-z0-9.-]+\.(exe|dmg|zip)$/.test(a.file) || !Number.isSafeInteger(a.bytes) ||
        a.bytes < 1 || !/^[a-f0-9]{64}$/.test(a.sha256) || !/^\d{4}-\d{2}-\d{2}T/.test(a.downloadVerifiedAt)) {
      throw new Error('Invalid verified download entry')
    }
    return { platform: platforms[a.platform], filename: a.file, bytes: a.bytes,
      sha256: a.sha256, verified_at: a.downloadVerifiedAt }
  })
  if (!artifacts.some(a => a.filename.endsWith('.exe')) || !artifacts.some(a => a.filename.endsWith('.dmg'))) throw new Error('Expected both desktop installers')
  return { scope: '历史记录：匿名完整下载文件，核对字节数与 SHA-256。', version: report.version,
    verified_at: report.issuedAt, artifacts }
}

function renderHistory(receipt, runs, delivery) {
  if (!/^\d+(?:\.\d+){2,3}$/.test(receipt.version) || !/^[a-f0-9]{64}$/.test(receipt.sha256)) throw new Error('Invalid Windows acceptance receipt')
  const date = delivery.verified_at.slice(0, 10)
  const dates = [...runs.map(run => run.finished_at.slice(0, 10)), date].sort()
  const labels = { Clean: 'Windows 全新安装', Upgrade: 'Windows 保留数据升级' }
  const windowsRows = runs.map(run => {
    if (!labels[run.mode] || run.candidate_sha256 !== receipt.sha256 || run.candidate_sha !== receipt.git_sha ||
        !/^\d{4}-\d{2}-\d{2}T/.test(run.finished_at) || !run.checks.length ||
        !run.checks.every(c => typeof c.passed === 'boolean')) throw new Error('Invalid historical installation run')
    const passed = run.checks.filter(c => c.passed).length
    const day = run.finished_at.slice(0, 10)
    return `<li><a href="/capabilities/assets/evidence/windows-delivery-${run.mode.toLowerCase()}.json">${labels[run.mode]}</a> · v${receipt.version} · <time datetime="${day}">${day}</time> · ${passed}/${run.checks.length} 项检查通过</li>`
  }).join('\n')
  return `<article id="verified-history" class="xc-plat-card">
<h2>已公开的验证记录</h2>
<p class="xc2-updated" data-ssot="updated-stamp">记录日期：<time datetime="${dates[0]}">${dates[0]}</time> 至 <time datetime="${dates.at(-1)}">${dates.at(-1)}</time></p>
<p><strong>Windows x64、macOS Apple Silicon · v${delivery.version}</strong><br><time datetime="${date}">${date}</time> · 公开分发的安装包已完成匿名整包下载，字节数与 SHA-256 均与发布记录一致。</p>
<details id="download-evidence" data-version="${delivery.version}">
<summary>查看文件大小与 SHA-256</summary>
<p><a id="download-evidence-source" href="/capabilities/assets/evidence/desktop-public-download-${delivery.version}.json">打开当次下载校验原件</a></p>
<p id="evidence-status" role="status"></p>
<ul id="evidence-files"></ul>
<button type="button" class="xc2-btn xc2-btn--ghost" id="retry-evidence" hidden>重新读取校验记录</button>
</details>
<ul>
${windowsRows}
</ul>
<p>以上 Windows 首装和升级检查在隔离测试机执行。<a href="/capabilities/assets/evidence/windows-delivery-receipt.json">查看安装包交付回执</a></p>
</article>`
}

const output = new Map()
const [clean, upgrade, receipt] = publicRuns.map(([file, reviewedBlob]) => {
  const raw = readFileSync(join(windows, file))
  const hash = createHash('sha1').update('blob ' + raw.length + '\0').update(raw).digest('hex')
  assert.equal(hash, reviewedBlob, 'Review public evidence before changing ' + file)
  output.set(join(site, 'capabilities/assets/evidence', file), raw)
  return JSON.parse(raw)
})
// Publish only the download fields from the internal distribution report.
const delivery = publicDownloads(JSON.parse(readFileSync(join(evidence,
  'delivery-node12-15-1.0.0.6-20261015/node14-server-distribution-final.json'), 'utf8')))
output.set(join(site, 'capabilities/assets/evidence/desktop-public-download-' + delivery.version + '.json'),
  Buffer.from(JSON.stringify(delivery, null, 2) + '\n'))
const page = join(site, 'verify.html')
const html = readFileSync(page, 'utf8')
const marker = /<!-- BEGIN VERIFIED HISTORY -->[\s\S]*?<!-- END VERIFIED HISTORY -->/g
assert.equal(Array.from(html.matchAll(marker)).length, 1, 'Missing or duplicate verify history block')
const result = html.replace(marker, () => '<!-- BEGIN VERIFIED HISTORY -->\n' +
  renderHistory(receipt, [clean, upgrade], delivery) + '\n<!-- END VERIFIED HISTORY -->')
output.set(page, Buffer.from(result))
const download = join(site, 'download.html')
const publicPlatforms = [...new Set(delivery.artifacts.map(file => file.platform))].sort().join('、')
const checkedDate = delivery.verified_at.slice(0, 10)
const archiveNote = `历史整包校验 · ${checkedDate} · <a href="/verify.html#verified-history">${publicPlatforms} v${delivery.version} 核验记录</a>`
const downloadHtml = readFileSync(download, 'utf8')
const noteMarker = /<!-- BEGIN DOWNLOAD EVIDENCE -->[\s\S]*?<!-- END DOWNLOAD EVIDENCE -->/g
assert.equal(Array.from(downloadHtml.matchAll(noteMarker)).length, 1, 'Missing or duplicate historical download note')
output.set(download, Buffer.from(downloadHtml.replace(noteMarker, () =>
  '<!-- BEGIN DOWNLOAD EVIDENCE -->' + archiveNote + '<!-- END DOWNLOAD EVIDENCE -->')))

for (const [path, bytes] of output) {
  if (process.argv.includes('--check')) {
    assert.ok(readFileSync(path).equals(bytes), 'Outdated public evidence: ' + path)
  } else {
    mkdirSync(dirname(path), { recursive: true })
    writeFileSync(path, bytes)
  }
}
