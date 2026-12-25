// 市场端已收敛为静态中文市场页：把 public/ 与 index.html 发布到 dist/。
import { copyFileSync, cpSync, mkdirSync, rmSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const dist = path.join(root, 'dist')

rmSync(dist, { recursive: true, force: true })
mkdirSync(dist, { recursive: true })
cpSync(path.join(root, 'public'), dist, { recursive: true })
copyFileSync(path.join(root, 'index.html'), path.join(dist, 'index.html'))
console.log(`[market-static] built ${dist}`)
