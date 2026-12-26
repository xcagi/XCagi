// 市场端已收敛为静态中文市场页：把 public/ 与 index.html 发布到 dist/，并从 lightMarkdown.ts 单一源构建 markdown.js。
import { copyFileSync, cpSync, mkdirSync, rmSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildStaticMarkdown } from './build-markdown.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const dist = path.join(root, 'dist')

rmSync(dist, { recursive: true, force: true })
mkdirSync(dist, { recursive: true })
cpSync(path.join(root, 'public'), dist, { recursive: true })
copyFileSync(path.join(root, 'index.html'), path.join(dist, 'index.html'))

await buildStaticMarkdown(path.join(dist, 'assets', 'zh-market'))

console.log(`[market-static] built ${dist}`)
