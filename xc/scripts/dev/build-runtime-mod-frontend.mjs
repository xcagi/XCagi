#!/usr/bin/env node
/** Compile a self-contained Mod entry before packaging/signing it. */
import { createRequire } from 'node:module'
import { readFile, mkdir } from 'node:fs/promises'
import { dirname, resolve, relative, isAbsolute, extname, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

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
const layerPath = relative(resolve(fhd, 'mods'), modRoot).split(sep)
const layered = layerPath.length === 2 && ['foundation', 'system', 'industry', 'custom'].includes(layerPath[0]) && layerPath[1] === manifest.id
// Keep esbuild's JS/CSS source labels stable when the management directory moves.
// Resolve imports against real files; never replace paths inside emitted source text.
const stableSourcePaths = {
  name: 'runtime-mod-source-paths',
  setup(build) {
    const files = new Map()
    function logicalPath(path) {
      const inside = relative(modRoot, path)
      if (inside === '..' || inside.startsWith(`..${sep}`) || isAbsolute(inside)) return path
      const logical = resolve(fhd, 'mods', manifest.id, inside)
      files.set(logical, path)
      return logical
    }
    build.onResolve({ filter: /.*/ }, async (args) => {
      if (args.pluginData?.runtimeModResolved) return
      if (args.kind === 'entry-point') return { path: logicalPath(source) }
      const importer = files.get(args.importer)
      if (!importer) return
      const resolved = await build.resolve(args.path, {
        kind: args.kind, importer, resolveDir: dirname(importer), pluginData: { runtimeModResolved: true },
      })
      return { ...resolved, path: resolved.external || resolved.errors.length ? resolved.path : logicalPath(resolved.path) }
    })
    build.onLoad({ filter: /.*/ }, async ({ path }) => {
      const actual = files.get(path)
      if (!actual) return
      const loader = { '.js': 'js', '.mjs': 'js', '.cjs': 'js', '.jsx': 'jsx', '.ts': 'ts', '.tsx': 'tsx', '.css': 'css', '.json': 'json' }[extname(actual)]
      if (loader) return { contents: await readFile(actual), loader, resolveDir: dirname(actual) }
    })
  },
}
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
const result = await build({
  entryPoints: [source], outfile: output, bundle: true, format: 'esm',
  platform: 'browser', target: 'es2022', metafile: true, write: false,
  ...(layered && runtime.compiler !== 'vue' && { plugins: [stableSourcePaths], absWorkingDir: dirname(fhd) }),
  ...(runtime.compiler === 'vue' && {
    plugins: [vueSfc],
    absWorkingDir: modRoot,
    minifyWhitespace: true,
    legalComments: 'inline',
    define: { 'process.env.NODE_ENV': '"production"', __VUE_OPTIONS_API__: 'true', __VUE_PROD_DEVTOOLS__: 'false', __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false' },
  }),
})
for (const entry of Object.values(result.metafile.outputs)) {
  if (entry.imports.some((item) => item.external)) throw new Error('Runtime Mod must bundle its dependencies; external imports are forbidden')
}
const { writeFile } = await import('node:fs/promises')
for (const file of result.outputFiles) await writeFile(file.path, file.contents)
process.stdout.write(JSON.stringify({ mod_id: manifest.id, sdk_version: 1, entry: runtime.entry, outputs: result.outputFiles.map((item) => relative(modRoot, item.path)) }) + '\n')
