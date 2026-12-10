const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { submissionId, submitOnce } = require('./notary-submission.cjs')
const id = '6314614c-2fbf-4739-a7a0-cce9de464044'
const other = '7314614c-2fbf-4739-a7a0-cce9de464044'
const url = (value) => `https://appstoreconnect.apple.com/notary/v2/submissions/${value}?`
const credentials = { key: '/private/key.p8', keyId: 'key-id', issuer: 'issuer' }
function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'notary-state-test-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  const file = path.join(dir, 'state.json')
  let submissions = 0
  return { file, count: () => submissions, options: {
    appPath: '/private/stage/XCAGI.app', sourceSha: 'a'.repeat(40), version: '1.0.1.3',
    stateFile: file, credentials,
    submit: async () => { submissions++; throw new Error(`NSURLErrorDomain Code=-1001 ${url(id)}`) },
  } }
}
test('only one unambiguous Apple submission URL is accepted', () => {
  assert.equal(submissionId(`${url(id)} ${url(id)}`), id)
  assert.equal(submissionId(`${url(id)} ${url(other)}`), null)
  assert.equal(submissionId(id), null)
  assert.equal(submissionId(`https://untrusted.example/${id}`), null)
})
test('timeout polls the original ID, staples and validates without another upload', async (t) => {
  const f = fixture(t); const calls = []
  await submitOnce({ ...f.options, run: async (args) => {
    calls.push(args)
    return { stdout: JSON.stringify({ id, status: 'Accepted' }) }
  } })
  assert.equal(f.count(), 1)
  assert.deepEqual(calls.map((args) => args.slice(0, 3)), [
    ['notarytool', 'wait', id], ['stapler', 'staple', '-v'], ['stapler', 'validate', '-v'],
  ])
  const raw = fs.readFileSync(f.file, 'utf8')
  assert.equal(JSON.parse(raw).status, 'accepted-and-stapled')
  assert.equal(fs.statSync(f.file).mode & 0o777, 0o600)
  assert.equal(raw.includes('/private'), false)
  assert.equal(raw.includes('key-id'), false)
})
for (const scenario of ['wrong-id', 'invalid-json', 'rejected', 'authentication', 'timeout', 'unknown-status', 'staple-failure']) {
  test(`${scenario} cannot approve or resubmit the app`, async (t) => {
    const f = fixture(t); let calls = 0
    await assert.rejects(submitOnce({ ...f.options, run: async (args) => {
      calls++
      if (scenario === 'authentication') throw new Error('401 unauthorized')
      if (scenario === 'timeout') throw new Error('NSURLErrorDomain Code=-1001')
      if (scenario === 'staple-failure' && args[0] === 'stapler') throw new Error('network unavailable')
      if (scenario === 'invalid-json') return { stdout: '{' }
      return { stdout: JSON.stringify({ id: scenario === 'wrong-id' ? other : id,
        status: scenario === 'rejected' ? 'Invalid' : scenario === 'unknown-status' ? 'Unknown' : 'Accepted' }) }
    } }))
    assert.equal(f.count(), 1)
    assert.equal(calls, scenario === 'timeout' ? 3 : scenario === 'staple-failure' ? 2 : 1)
    assert.notEqual(JSON.parse(fs.readFileSync(f.file)).status, 'accepted-and-stapled')
    await assert.rejects(submitOnce(f.options), /existing receipt/)
    assert.equal(f.count(), 1)
  })
}
for (const message of ['upload connection reset', `${url(id)} ${url(other)}`]) {
  test('unknown or ambiguous submission is preserved without polling', async (t) => {
    const f = fixture(t); let calls = 0
    await assert.rejects(submitOnce({ ...f.options, submit: async () => { throw new Error(message) },
      run: async () => { calls++ } }), /outcome unknown/)
    assert.equal(calls, 0)
    assert.equal(JSON.parse(fs.readFileSync(f.file)).status, 'unknown')
  })
}
test('normal SDK success is called once and records its completed result', async (t) => {
  const f = fixture(t); let calls = 0
  await submitOnce({ ...f.options, submit: async () => { calls++ }, run: async () => assert.fail('unexpected poll') })
  assert.equal(calls, 1)
  assert.equal(JSON.parse(fs.readFileSync(f.file)).status, 'accepted-and-stapled')
})
test('failure to persist intent prevents the SDK upload', async (t) => {
  const f = fixture(t)
  fs.writeFileSync(path.join(path.dirname(f.file), 'blocked'), 'file')
  await assert.rejects(submitOnce({ ...f.options, stateFile: path.join(path.dirname(f.file), 'blocked', 'state') }))
  assert.equal(f.count(), 0)
})
