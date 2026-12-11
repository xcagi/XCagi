/** Preserve a submission with an unknown outcome; never replay an SDK upload. */
const fs = require('node:fs')
const path = require('node:path')
const { promisify } = require('node:util')
const execFile = promisify(require('node:child_process').execFile)
const uuid = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'

function submissionId(message) {
  const ids = [...String(message).matchAll(new RegExp(
    `https://appstoreconnect\\.apple\\.com/notary/v2/submissions/(${uuid})(?=[?/#\\s]|$)`, 'gi',
  ))].map((match) => match[1].toLowerCase())
  const unique = [...new Set(ids)]
  return unique.length === 1 ? unique[0] : null
}

function saveState(file, state) {
  if (!file) return
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const temporary = `${file}.${process.pid}.tmp`
  const fd = fs.openSync(temporary, 'wx', 0o600)
  try {
    fs.writeFileSync(fd, `${JSON.stringify(state)}\n`)
    fs.fsyncSync(fd)
  } finally { fs.closeSync(fd) }
  fs.renameSync(temporary, file)
}

async function nativeRun(args) {
  const env = { ...process.env }
  for (const name of ['APP_STORE_CONNECT_API_PRIVATE_KEY_BASE64', 'APPLE_APP_SPECIFIC_PASSWORD', 'APPLE_ID_PASSWORD']) delete env[name]
  return execFile('/usr/bin/xcrun', args, { env, timeout: 330000, maxBuffer: 1024 * 1024 })
}

async function submitOnce({ submit, appPath, credentials, stateFile, sourceSha, version, run = nativeRun }) {
  if (stateFile && fs.existsSync(stateFile)) throw new Error('[notarize] existing receipt requires reconciliation before rebuilding')
  const state = { schema_version: 1, source_sha: sourceSha || '', product_version: version || '', app: path.basename(appPath), status: 'submitting', submission_id: null }
  const record = (status) => { state.status = status; state.updated_at = new Date().toISOString(); saveState(stateFile, state) }
  record('submitting')
  try {
    await submit()
    record('accepted-and-stapled')
    return
  } catch (error) {
    state.submission_id = submissionId(error && error.message)
    record('unknown')
  }
  // A timeout without an unambiguous original submission ID cannot be retried safely.
  if (!state.submission_id || !credentials) throw new Error('[notarize] outcome unknown; preserved receipt, upload will not be replayed')
  record('pending')
  const auth = ['--key', credentials.key, '--key-id', credentials.keyId, '--issuer', credentials.issuer]
  for (let attempt = 0; attempt < 3; attempt++) {
    let output
    try {
      output = await run(['notarytool', 'wait', state.submission_id, ...auth, '--output-format', 'json', '--timeout', '5m'])
    } catch (error) {
      const text = `${error.stdout || ''}\n${error.stderr || ''}\n${error.message || ''}`
      // A permanent authentication failure must not become a retry loop.
      if (/401|403|unauthorized|forbidden|invalid credentials/i.test(text)) break
      if (!/-1001|-1009|timed?\s*out|timeout|ETIMEDOUT|ECONNRESET|in progress/i.test(text)) break
      continue
    }
    let result
    try { result = JSON.parse(output.stdout) } catch { break }
    if (typeof result.id !== 'string' || result.id.toLowerCase() !== state.submission_id) break
    if (result.status === 'Invalid' || result.status === 'Rejected') {
      record('rejected')
      throw new Error('[notarize] original submission rejected')
    }
    if (result.status === 'In Progress') continue
    if (result.status !== 'Accepted') break
    record('accepted-awaiting-staple')
    try {
      await run(['stapler', 'staple', '-v', appPath])
      await run(['stapler', 'validate', '-v', appPath])
    } catch {
      throw new Error('[notarize] original submission accepted; stapling requires reconciliation')
    }
    record('accepted-and-stapled')
    return
  }
  throw new Error('[notarize] original submission still requires reconciliation; upload will not be replayed')
}
module.exports = { submissionId, submitOnce, saveState }
