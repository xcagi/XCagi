import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

export async function buildStaticMarkdown(outDir) {
  await build({
    configFile: false,
    logLevel: 'silent',
    build: {
      outDir,
      emptyOutDir: false,
      lib: {
        entry: path.join(root, 'src', 'utils', 'staticMarkdownEntry.ts'),
        name: 'XCAGIMarkdownBundle',
        formats: ['iife'],
        fileName: () => 'markdown.js',
      },
    },
  })
}
