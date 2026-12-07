import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const desktopPublic = new URL('../../../../xc/frontend/public/', import.meta.url)
const marketPublic = new URL('../public/', import.meta.url)
const filenames = ['brand-xc-logo.jpg', 'ai-butler-female-avatar-v1.png', 'ai-butler-male-avatar-v1.jpg']

// The marketplace and website widget use the desktop brand assets at their legacy public URLs.
export function materializeSiteBrand() {
  const assets = filenames.map((name) => [name, readFileSync(new URL(name, desktopPublic))])
  mkdirSync(marketPublic, { recursive: true })
  for (const [name, bytes] of assets) {
    const target = new URL(name, marketPublic)
    const staging = new URL(`.${name}.${process.pid}.tmp`, marketPublic)
    try {
      writeFileSync(staging, bytes)
      renameSync(staging, target)
    } finally {
      rmSync(staging, { force: true })
    }
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) materializeSiteBrand()
