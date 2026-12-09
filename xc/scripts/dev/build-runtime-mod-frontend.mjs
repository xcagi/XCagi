#!/usr/bin/env node
/** Compile a self-contained Mod entry before packaging/signing it. */
import { createRequire } from 'node:module'
import { readFile, mkdir, mkdtemp, rm, symlink } from 'node:fs/promises'
import { basename, dirname, resolve, relative, isAbsolute } from 'node:path'
import { fileURLToPath } from 'node:url'
import { tmpdir } from 'node:os'

const fhd = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const require = createRequire(resolve(fhd, 'frontend/package.json'))
const { build } = require('esbuild')
const modRoot = resolve(process.argv[2] || '')
if (!process.argv[2]) throw new Error('Usage: node build-runtime-mod-frontend.mjs <mod-root>')
const manifest = JSON.parse(await readFile(resolve(modRoot, 'manifest.json'), 'utf8'))
const runtime = manifest.frontend?.runtime
if (runtime?.sdk_version !== 1) throw new Error('Expected frontend.runtime.sdk_version=1')
function localPath(value, prefix) {
  if (typeof value !== 'string' || !value.startsWith(prefix)) throw new Error(`Expected local ${prefix} path`)
  const path = resolve(modRoot, value)
  const inside = relative(modRoot, path)
  if (inside.startsWith('..') || isAbsolute(inside)) throw new Error('Mod build path escapes source root')
  return path
}
const source = localPath(runtime.source, 'frontend/src/')
const output = localPath(runtime.entry, 'frontend/runtime/')
await mkdir(dirname(output), { recursive: true })
// Vue workspace pages use the same signed, self-contained entry as plain JS Mods.
const vueSfc = {
  name: 'runtime-mod-vue',
  setup(build) {
    build.onResolve({ filter: /^vue$/ }, () => ({ path: require.resolve('vue/dist/vue.runtime.esm-bundler.js') }))
    build.onLoad({ filter: /\.vue$/ }, async ({ path }) => {
      const { parse, compileScript } = require('@vue/compiler-sfc')
      const source = await readFile(path, 'utf8')
      const { descriptor, errors } = parse(source, { filename: path })
      if (errors.length) throw Error(errors.map(String).join('\n'))
      if (!descriptor.scriptSetup || descriptor.styles.length) {
        throw Error('Runtime Vue files require script setup and separate CSS imports: ' + path)
      }
      const compiled = compileScript(descriptor, {
        id: relative(modRoot, path), inlineTemplate: true, isProd: true,
      })
      return { contents: compiled.content, loader: descriptor.scriptSetup.lang === 'ts' ? 'ts' : 'js' }
    })
  },
}
const options = {
  entryPoints: [source], outfile: output, bundle: true, format: 'esm',
  platform: 'browser', target: 'es2022', metafile: true, write: false,
  ...(runtime.compiler === 'vue' && {
    plugins: [vueSfc],
    absWorkingDir: modRoot,
    minifyWhitespace: true,
    legalComments: 'inline',
    define: { 'process.env.NODE_ENV': '"production"', __VUE_OPTIONS_API__: 'true', __VUE_PROD_DEVTOOLS__: 'false', __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false' },
  }),
}
// Keep the original package-relative source names in shared signed JS/CSS bundles.
// The checkout layout and the caller's working directory are not package inputs.
// Account-scoped deliveries retain their separately versioned compiler contract.
const parent = dirname(modRoot)
const managedLayout = basename(modRoot) === manifest.id && (basename(parent) === 'mods' ||
  (['foundation', 'system', 'industry', 'custom'].includes(basename(parent)) && basename(dirname(parent)) === 'mods'))
let workspace, result
try {
  if (managedLayout && runtime.compiler !== 'vue' && manifest.scope !== 'account') {
    if (typeof manifest.id !== 'string' || !/^[a-z0-9][a-z0-9._-]*$/i.test(manifest.id)) {
      throw new Error('Expected a local Mod identifier')
    }
    workspace = await mkdtemp(resolve(tmpdir(), 'xcagi-runtime-build-'))
    const logicalRoot = resolve(workspace, 'xc/mods', manifest.id)
    await mkdir(dirname(logicalRoot), { recursive: true })
    await symlink(modRoot, logicalRoot, 'junction')
    Object.assign(options, {
      entryPoints: [resolve(logicalRoot, runtime.source)],
      absWorkingDir: workspace, preserveSymlinks: true,
    })
  }
  result = await build(options)
} finally {
  if (workspace) await rm(workspace, { recursive: true, force: true })
}
for (const entry of Object.values(result.metafile.outputs)) {
  if (entry.imports.some((item) => item.external)) throw new Error('Runtime Mod must bundle its dependencies; external imports are forbidden')
}
const { writeFile } = await import('node:fs/promises')
for (const file of result.outputFiles) await writeFile(file.path, file.contents)
process.stdout.write(JSON.stringify({ mod_id: manifest.id, sdk_version: 1, entry: runtime.entry, outputs: result.outputFiles.map((item) => relative(modRoot, item.path)) }) + '\n')
