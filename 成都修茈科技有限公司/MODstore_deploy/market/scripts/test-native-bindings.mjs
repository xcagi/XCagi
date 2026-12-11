import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { requiredBindings, repair } from './install-native-bindings.mjs'

const lock = JSON.parse(readFileSync(new URL('../package-lock.json', import.meta.url)))
for (const [platform, arch, libc, name] of [
  ['darwin', 'arm64', 'glibc', '@rolldown/binding-darwin-arm64'],
  ['darwin', 'x64', 'glibc', '@rolldown/binding-darwin-x64'],
  ['linux', 'x64', 'glibc', '@rolldown/binding-linux-x64-gnu'],
  ['linux', 'arm64', 'glibc', '@rolldown/binding-linux-arm64-gnu'],
  ['linux', 'arm64', 'musl', '@rolldown/binding-linux-arm64-musl'],
  ['win32', 'x64', 'glibc', '@rolldown/binding-win32-x64-msvc'],
  ['win32', 'arm64', 'glibc', '@rolldown/binding-win32-arm64-msvc'],
]) {
  test(`select the exact locked binding for ${platform}-${arch}-${libc}`, () => {
    assert.deepEqual(requiredBindings(lock, platform, arch, libc), [
      { name, version: lock.packages['node_modules/rolldown'].version, owner: 'rolldown' },
    ])
  })
}
test('unsupported CPU cannot silently select x64', () => {
  assert.throws(() => requiredBindings(lock, 'darwin', 'riscv64', 'glibc'), /unambiguous/)
})
for (const broken of ['version', 'integrity', 'entry']) {
  test(`reject inconsistent locked native ${broken}`, () => {
    const copy = structuredClone(lock)
    const key = 'node_modules/@rolldown/binding-darwin-arm64'
    if (broken === 'version') copy.packages[key].version = '0.0.0'
    if (broken === 'integrity') delete copy.packages[key].integrity
    if (broken === 'entry') delete copy.packages[key]
    assert.throws(() => requiredBindings(copy, 'darwin', 'arm64', 'glibc'))
  })
}
test('missing binding uses npm without recursive scripts or lock changes', (t) => {
  const root = mkdtempSync(join(tmpdir(), 'native-binding-test-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  writeFileSync(join(root, 'package-lock.json'), JSON.stringify(lock))
  mkdirSync(join(root, 'node_modules/rolldown'), { recursive: true })
  writeFileSync(join(root, 'node_modules/rolldown/package.json'), JSON.stringify({ version: lock.packages['node_modules/rolldown'].version }))
  const libc = process.platform === 'linux' && !process.report.getReport().header.glibcVersionRuntime ? 'musl' : 'glibc'
  const [binding] = requiredBindings(lock, process.platform, process.arch, libc)
  const cli = join(root, 'npm-fixture.cjs')
  writeFileSync(cli, `const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
    const args=process.argv.slice(2);
    for(const value of ['install','--no-save','--ignore-scripts','--include=optional',${JSON.stringify(binding.name + '@' + binding.version)}]) assert(args.includes(value));
    const dir=path.join(process.cwd(),'node_modules',${JSON.stringify(binding.name)});
    fs.mkdirSync(dir,{recursive:true});
    fs.writeFileSync(path.join(dir,'package.json'),JSON.stringify({version:${JSON.stringify(binding.version)}}));
    fs.writeFileSync(path.join(dir,'fixture.node'),'synthetic metadata fixture, never executed');`)
  const previous = process.env.npm_execpath
  process.env.npm_execpath = cli
  try { repair(root) } finally {
    if (previous === undefined) delete process.env.npm_execpath
    else process.env.npm_execpath = previous
  }
  assert.deepEqual(JSON.parse(readFileSync(join(root, 'package-lock.json'))), lock)
})
