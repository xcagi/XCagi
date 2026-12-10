import { expect, it, vi } from 'vitest'
import { mount } from '../../mods/tools/xcagi-data-key-audit/frontend/src/index.js'

const receipt = () => ({
  ok: true, json: async () => ({
    success: true,
    data: {
      schema: 'business_key_audit.v1', record_count: 3, verdict: 'review_required',
      key_columns: ['id', 'site'], record_index_base: 1,
      missing_key_records: [3], duplicate_groups: [[1, 2]], duplicate_record_count: 2,
      source_sha256: 'a'.repeat(64), source_modified: false,
    },
  }),
})

function setup(request) {
  const root = document.createElement('main')
  const controller = new AbortController()
  const unmount = mount(root, {request, signal: controller.signal})
  const [csv, keys] = root.querySelectorAll('textarea')
  const [run, clear] = root.querySelectorAll('button')
  const status = root.querySelector('[role=status]')
  const output = root.querySelector('pre')
  return {root, csv, keys, run, clear, status, output, close() { controller.abort(); unmount() }}
}

it('validates input, sends only CSV and key columns, and renders a real response shape', async () => {
  const request = vi.fn(async () => receipt())
  const ui = setup(request)
  ui.run.click()
  expect(request).not.toHaveBeenCalled()
  ui.csv.value = 'id,site\n001,A\n001,A\n,B'
  ui.keys.value = 'id\nsite'
  ui.run.click()
  await vi.waitFor(() => expect(ui.status.textContent).toBe('存在异常，待复核'))
  const [path, init] = request.mock.calls[0]
  expect(path).toBe('/audit')
  expect(JSON.parse(init.body)).toEqual({csv_text: ui.csv.value, key_columns: ['id', 'site']})
  expect(ui.output.textContent).toContain('空主键记录：3')
  expect(ui.output.textContent).toContain('重复主键组：1、2')
  expect(ui.output.textContent).toContain('审计范围：仅本次输入，不含其他批次')
  request.mockResolvedValueOnce({ok: false, json: async () => ({detail: '无权使用'})})
  ui.run.click()
  await vi.waitFor(() => expect(ui.status.textContent).toBe('无权使用'))
  expect(ui.output.textContent).toBe('')
  request.mockResolvedValueOnce({ok: true, json: async () => ({success: true, data: {verdict: 'pass'}})})
  ui.run.click()
  await vi.waitFor(() => expect(ui.status.textContent).toContain('回执不完整'))
  expect(ui.output.textContent).toBe('')
  ui.close()
})

it('clearing or unmounting never shows a late response or retains input', async () => {
  let resolve
  const request = vi.fn(() => new Promise(r => { resolve = r }))
  const ui = setup(request)
  ui.csv.value = 'id\n1'
  ui.keys.value = 'id'
  ui.run.click()
  ui.clear.click()
  resolve(receipt())
  await Promise.resolve()
  await Promise.resolve()
  expect(ui.csv.value).toBe('')
  expect(ui.output.textContent).toBe('')
  expect(ui.status.textContent).toBe('')
  ui.csv.value = 'id\n2'
  ui.keys.value = 'id'
  ui.run.click()
  ui.close()
  resolve(receipt())
  await Promise.resolve()
  await Promise.resolve()
  expect(ui.root.childElementCount).toBe(0)
  expect(ui.csv.value).toBe('')
  expect(ui.output.textContent).toBe('')
})

it.each([
  ['false pass', {verdict: 'pass'}],
  ['wrong columns', {key_columns: ['site', 'id']}],
  ['out-of-range record', {missing_key_records: [4]}],
  ['overlapping records', {missing_key_records: [2]}],
  ['singleton duplicate', {duplicate_groups: [[1]], duplicate_record_count: 1}],
  ['wrong duplicate count', {duplicate_record_count: 1}],
  ['repeated ordinal', {duplicate_groups: [[1, 1]]}],
  ['zero records', {record_count: 0}],
  ['wrong ordinal base', {record_index_base: 0}],
  ['invalid group shape', {duplicate_groups: ['12']}],
  ['non-string digest', {source_sha256: ['a'.repeat(64)]}],
])('rejects inconsistent audit receipt: %s', async (_, patch) => {
  const original = await receipt().json()
  const request = vi.fn(async () => ({ok: true, json: async () => ({
    ...original, data: {...original.data, ...patch},
  })}))
  const ui = setup(request)
  ui.csv.value = 'id,site\n001,A\n001,A\n,B'
  ui.keys.value = 'id\nsite'
  ui.run.click()
  await vi.waitFor(() => expect(ui.status.textContent).toContain('回执不完整'))
  expect(ui.output.textContent).toBe('')
  ui.close()
})

function deferredFile(ui) {
  let resolve, reject
  const pending = new Promise((a, b) => { resolve = a; reject = b })
  const file = ui.root.querySelector('input[type=file]')
  Object.defineProperty(file, 'files', {
    configurable: true, value: [{size: 20, arrayBuffer: () => pending}],
  })
  file.dispatchEvent(new Event('change'))
  return {
    finish(text) { resolve(new TextEncoder().encode(text).buffer) },
    fail() { reject(new Error('file unreadable')) },
  }
}

it('keeps the selected CSV read alive while the user enters key columns', async () => {
  const request = vi.fn(async () => receipt())
  const ui = setup(request)
  const pending = deferredFile(ui)
  ui.keys.value = 'id\nsite'
  ui.keys.dispatchEvent(new Event('input'))
  expect(ui.run.disabled).toBe(true)
  ui.run.click()
  expect(request).not.toHaveBeenCalled()
  const raw = 'id,site\n001,A\n001,A\n,B'
  pending.finish(raw)
  await vi.waitFor(() => expect(ui.csv.value).toBe(raw))
  expect(ui.run.disabled).toBe(false)
  ui.run.click()
  await vi.waitFor(() => expect(ui.status.textContent).toBe('存在异常，待复核'))
  expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({csv_text: raw, key_columns: ['id', 'site']})
  ui.close()
})

it('reports a file failure even after a key edit and allows a new read', async () => {
  const ui = setup(vi.fn())
  const pending = deferredFile(ui)
  ui.keys.value = 'id'
  ui.keys.dispatchEvent(new Event('input'))
  pending.fail()
  await vi.waitFor(() => expect(ui.status.textContent).toContain('无法读取 CSV'))
  expect(ui.run.disabled).toBe(false)
  const retry = deferredFile(ui)
  retry.finish('id\n2')
  await vi.waitFor(() => expect(ui.csv.value).toBe('id\n2'))
  ui.close()
})

it.each(['manual', 'clear'])('does not overwrite %s input with an obsolete file', async mode => {
  const ui = setup(vi.fn())
  const pending = deferredFile(ui)
  if (mode === 'manual') {
    ui.csv.value = 'id\n2'
    ui.csv.dispatchEvent(new Event('input'))
  } else {
    ui.clear.click()
  }
  pending.finish('id\n1')
  await Promise.resolve()
  await Promise.resolve()
  expect(ui.csv.value).toBe(mode === 'manual' ? 'id\n2' : '')
  expect(ui.run.disabled).toBe(false)
  ui.close()
})

it('does not unlock a newer file read when the old one finishes', async () => {
  const ui = setup(vi.fn())
  const old = deferredFile(ui)
  const current = deferredFile(ui)
  old.finish('id\n1')
  await Promise.resolve()
  await Promise.resolve()
  expect(ui.csv.value).toBe('')
  expect(ui.run.disabled).toBe(true)
  current.finish('id\n2')
  await vi.waitFor(() => expect(ui.csv.value).toBe('id\n2'))
  expect(ui.run.disabled).toBe(false)
  ui.close()
})

it('preserves BOM and mixed embedded CRLF/LF from a file until manual CSV editing', async () => {
  const request = vi.fn(async () => receipt())
  const ui = setup(request)
  const pending = deferredFile(ui)
  ui.keys.value = 'id\nsite'
  const raw = '\uFEFFid,site\r\n"A\r\nB",X\r\n"A\nB",X\r\n'
  pending.finish(raw)
  await vi.waitFor(() => expect(ui.run.disabled).toBe(false))
  ui.run.click()
  await vi.waitFor(() => expect(ui.status.textContent).toBe('存在异常，待复核'))
  expect(JSON.parse(request.mock.calls[0][1].body).csv_text).toBe(raw)
  ui.csv.value = 'id,site\nmanual,X'
  ui.csv.dispatchEvent(new Event('input'))
  ui.run.click()
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(JSON.parse(request.mock.calls[1][1].body).csv_text).toBe('id,site\nmanual,X')
  ui.close()
})

it('drops original file text on clear or replacement failure', async () => {
  const request = vi.fn(async () => receipt())
  const ui = setup(request)
  const pending = deferredFile(ui)
  pending.finish('id,site\r\nold,X')
  await vi.waitFor(() => expect(ui.run.disabled).toBe(false))
  const replacement = deferredFile(ui)
  replacement.fail()
  await vi.waitFor(() => expect(ui.status.textContent).toContain('无法读取 CSV'))
  ui.keys.value = 'id\nsite'
  ui.run.click()
  expect(request).not.toHaveBeenCalled()
  const next = deferredFile(ui)
  next.finish('id,site\r\nnew,X')
  await vi.waitFor(() => expect(ui.run.disabled).toBe(false))
  ui.clear.click()
  ui.keys.value = 'id\nsite'
  ui.run.click()
  expect(request).not.toHaveBeenCalled()
  ui.close()
})

it('never truncates an oversized paste into a successful partial audit', async () => {
  const request = vi.fn(async () => receipt())
  const ui = setup(request)
  const prefix = 'id,note\n' + Array.from({length: 199}, (_, i) =>
    String(i).padStart(4, '0') + ',' + 'x'.repeat(994) + '\n').join('') +
    '0999,' + 'x'.repeat(986) + '\n'
  expect(prefix.length).toBe(200000)
  const raw = prefix + '0000,last\n'
  expect(ui.csv.hasAttribute('maxlength')).toBe(false)
  ui.csv.value = raw
  ui.csv.dispatchEvent(new Event('input'))
  ui.keys.value = 'id'
  ui.run.click()
  expect(request).not.toHaveBeenCalled()
  expect(ui.csv.value).toBe(raw)
  expect(ui.status.textContent).toContain('200000')
  expect(ui.status.textContent).toContain('分批无法检查跨批重复主键')
  expect(ui.output.textContent).toBe('')
  ui.close()
})

it.each(['manual', 'file'])('matches backend Unicode code point limits for %s input', async mode => {
  const request = vi.fn(async () => receipt())
  const ui = setup(request)
  const head = 'id,site\n001,' + '😀'.repeat(99990) + '\n002,'
  const tail = '\n003,x'
  const exact = head + '😀'.repeat(200000 - [...head].length - tail.length) + tail
  ui.keys.value = 'id\nsite'
  expect([...exact].length).toBe(200000)
  const input = async text => {
    if (mode === 'file') {
      const pending = deferredFile(ui)
      pending.finish(text)
      await vi.waitFor(() => expect(ui.run.disabled).toBe(false))
    } else {
      ui.csv.value = text
      ui.csv.dispatchEvent(new Event('input'))
    }
  }
  await input(exact)
  ui.run.click()
  await vi.waitFor(() => expect(ui.run.disabled).toBe(false))
  expect(JSON.parse(request.mock.calls[0][1].body).csv_text).toBe(exact)
  await input(exact + 'x')
  ui.run.click()
  expect(request).toHaveBeenCalledTimes(1)
  expect(ui.output.textContent).toBe('')
  ui.close()
})


it.each([['byte limit', 800001], ['decoded character limit', 200001]])('explains cross-batch scope for file %s', async (_, size) => {
  const request = vi.fn()
  const ui = setup(request)
  const file = ui.root.querySelector('input[type=file]')
  const arrayBuffer = vi.fn(async () => new TextEncoder().encode('x'.repeat(200001)).buffer)
  Object.defineProperty(file, 'files', {configurable: true, value: [{size, arrayBuffer}]})
  file.dispatchEvent(new Event('change'))
  await vi.waitFor(() => expect(ui.status.textContent).toContain('分批无法检查跨批重复主键'))
  expect(ui.status.textContent).toContain('本次未审计')
  expect(ui.csv.value).toBe('')
  expect(ui.output.textContent).toBe('')
  expect(ui.run.disabled).toBe(false)
  expect(request).not.toHaveBeenCalled()
  expect(arrayBuffer).toHaveBeenCalledTimes(size > 800000 ? 0 : 1)
  ui.close()
})
