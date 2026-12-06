import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const runtimeDir = fileURLToPath(new URL('../../.runtime/', import.meta.url))

/** Each development API publishes its actual listening port in its own file. */
export function resolveApiBase(envApiBase, { portFile = 'api.port', defaultPort = 5000 } = {}) {
  if (envApiBase) return envApiBase
  try {
    const port = Number(fs.readFileSync(path.resolve(runtimeDir, portFile), 'utf8').trim())
    if (Number.isInteger(port) && port > 0 && port <= 65535) return `http://127.0.0.1:${port}`
  } catch {
    // A backend that has not started yet has no port file.
  }
  return `http://127.0.0.1:${defaultPort}`
}
