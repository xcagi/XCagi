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

function renderHistory(receipt, runs, delivery) {
  if (!/^\d+(?:\.\d+){2,3}$/.test(receipt.version) || !/^[a-f0-9]{64}$/.test(receipt.sha256)) throw new Error('Invalid Windows acceptance receipt')
  if (!/^\d+(?:\.\d+){2,3}$/.test(delivery.version) || !/^\d{4}-\d{2}-\d{2}T/.test(delivery.issuedAt) || delivery.result !== 'PASS') throw new Error('Historical desktop delivery is unverified')
  const platforms = { windowsX64: 'Windows x64', macArm64: 'macOS Apple Silicon' }
  const files = delivery.actualArtifacts.filter(a => /\.(exe|dmg)$/.test(a.file))
  if (files.length !== 2 || new Set(files.map(a => a.platform)).size !== 2 ||
      !files.every(a => platforms[a.platform] && a.version === delivery.version && a.result === 'PASS' && /^[a-f0-9]{64}$/.test(a.sha256))) throw new Error('Incomplete historical desktop acceptance')
  const date = delivery.issuedAt.slice(0, 10)
  const summary = files.map(a => `<dt>${platforms[a.platform]}</dt><dd><code>${a.sha256}</code></dd>`).join('\n')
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
<h2>已公开的安装验收记录</h2>
<p><strong>Windows x64、macOS Apple Silicon · v${delivery.version}</strong><br><time datetime="${date}">${date}</time> · 安装与更新交付验收通过。记录覆盖当次安装包，当前可下载版本见 <a href="/download">下载中心</a>。</p>
<details><summary>当次验收安装包的 SHA-256</summary><dl class="xc2-kv">
${summary}
</dl></details>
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
// Only version, date and install-package hashes from this internal report are public.
const delivery = JSON.parse(readFileSync(join(evidence,
  'delivery-node12-15-1.0.0.6-20261015/node14-node15-server-delivery-final.json'), 'utf8'))
const page = join(site, 'verify.html')
const html = readFileSync(page, 'utf8')
const marker = /<!-- BEGIN VERIFIED HISTORY -->[\s\S]*?<!-- END VERIFIED HISTORY -->/g
assert.equal(Array.from(html.matchAll(marker)).length, 1, 'Missing or duplicate verify history block')
const result = html.replace(marker, () => '<!-- BEGIN VERIFIED HISTORY -->\n' +
  renderHistory(receipt, [clean, upgrade], delivery) + '\n<!-- END VERIFIED HISTORY -->')
output.set(page, Buffer.from(result))
for (const [path, bytes] of output) {
  if (process.argv.includes('--check')) {
    assert.ok(readFileSync(path).equals(bytes), 'Outdated public evidence: ' + path)
  } else {
    mkdirSync(dirname(path), { recursive: true })
    writeFileSync(path, bytes)
  }
}
