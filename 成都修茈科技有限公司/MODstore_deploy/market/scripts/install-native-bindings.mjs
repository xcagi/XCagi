#!/usr/bin/env node
/** Repair optional bindings with npm, using this checkout's exact locked tool versions. */
import { spawnSync } from 'node:child_process'
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const TOOLS = { rolldown: '@rolldown/binding-', rollup: '@rollup/rollup-', esbuild: '@esbuild/' }

export function requiredBindings(lock, platform, arch, libc) {
  if (lock.lockfileVersion < 2 || !lock.packages) throw Error('Run npm ci with the committed package-lock.json')
  const selected = []
  for (const [owner, prefix] of Object.entries(TOOLS)) {
    const tool = lock.packages['node_modules/' + owner]
    if (!tool) continue // Do not introduce tools absent from this project.
    const matches = Object.keys(tool.optionalDependencies || {}).filter(name => {
      const item = lock.packages['node_modules/' + name]
      if (!name.startsWith(prefix) || !item?.os?.includes(platform) || !item.cpu?.includes(arch)) return false
      if (platform === 'linux' && /-(?:musl|gnu|gnueabihf)$/.test(name)) {
        return libc === 'musl' ? name.endsWith('-musl') : /-(?:gnu|gnueabihf)$/.test(name)
      }
      return true
    })
    if (matches.length !== 1) throw Error(`No unambiguous locked ${owner} binding for ${platform}-${arch}`)
    const name = matches[0]
    const item = lock.packages['node_modules/' + name]
    if (!/^@[a-z0-9-]+\/[a-z0-9-]+$/.test(name) || item.version !== tool.version ||
        tool.optionalDependencies[name] !== item.version || !/^sha512-[A-Za-z0-9+/]+=*$/.test(item.integrity || '')) {
      throw Error(`Locked ${owner} binding identity is inconsistent`)
    }
    selected.push({ name, version: item.version, owner })
  }
  if (!selected.length) throw Error('No locked native tool found; run npm ci')
  return selected
}

function installed(root, binding) {
  const dir = join(root, 'node_modules', binding.name)
  try {
    if (JSON.parse(readFileSync(join(dir, 'package.json'), 'utf8')).version !== binding.version) return false
    const files = readdirSync(dir)
    return files.some(name => name.endsWith('.node')) ||
      (binding.owner === 'esbuild' && (files.includes('esbuild.exe') || readdirSync(join(dir, 'bin')).includes('esbuild')))
  } catch { return false }
}

export function repair(root = ROOT) {
  const original = readFileSync(join(root, 'package-lock.json'))
  const libc = process.platform === 'linux' && !process.report.getReport().header.glibcVersionRuntime ? 'musl' : 'glibc'
  const bindings = requiredBindings(JSON.parse(original), process.platform, process.arch, libc)
  for (const binding of bindings) {
    const tool = JSON.parse(readFileSync(join(root, 'node_modules', binding.owner, 'package.json'), 'utf8'))
    if (tool.version !== binding.version) throw Error(`Installed ${binding.owner} differs from lock; run npm ci`)
  }
  const missing = bindings.filter(binding => !installed(root, binding))
  if (missing.length) {
    // npm owns download/integrity checks. Ignore lifecycle scripts to avoid
    // recursively running this project's postinstall; --no-save retains the lock.
    const args = ['install', '--ignore-scripts', '--no-save', '--include=optional', '--no-audit', '--no-fund',
      ...missing.map(binding => `${binding.name}@${binding.version}`)]
    const cli = process.env.npm_execpath
    const result = cli
      ? spawnSync(process.execPath, [cli, ...args], { cwd: root, stdio: 'inherit' })
      : spawnSync('npm', args, { cwd: root, stdio: 'inherit', shell: process.platform === 'win32' })
    if (result.status !== 0 || result.error) throw Error('npm could not repair locked optional bindings; run npm ci --include=optional')
  }
  if (!readFileSync(join(root, 'package-lock.json')).equals(original)) throw Error('Package lock changed during optional binding repair; review before building')
  if (bindings.some(binding => !installed(root, binding))) throw Error('Locked native binding is still missing')
  console.log(`Native bindings verified: ${bindings.map(binding => `${binding.name}@${binding.version}`).join(', ')}`)
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { repair() } catch (error) { console.error(error.message); process.exitCode = 1 }
}
