import http from 'node:http'

// Health/status probes must never buffer an unbounded response in Electron's main process.
const MAX_PROBE_BODY_BYTES = 4 * 1024 * 1024

export function loopbackHttpGet(url: string, timeoutMs: number): Promise<{
  ok: boolean
  getHeader(name: string): string
  json(): Promise<unknown>
}> {
  return new Promise((resolve, reject) => {
    const parsed = new URL(url)
    if (parsed.protocol !== 'http:' || parsed.hostname !== '127.0.0.1') {
      throw new Error('backend probe requires an HTTP IPv4 loopback URL')
    }
    let settled = false
    let timer: NodeJS.Timeout
    const fail = (error: Error) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      reject(error)
      req.destroy()
    }
    const req = http.get(parsed, { agent: false }, res => { // Bypass globalAgent proxyEnv.
      const chunks: Buffer[] = []
      let size = 0
      res.on('error', fail)
      res.on('aborted', () => fail(new Error('loopback GET response aborted')))
      res.on('close', () => {
        if (!settled) fail(new Error('loopback GET response closed before completion'))
      })
      res.on('data', chunk => {
        if (settled) return
        const buffer = Buffer.from(chunk)
        size += buffer.length
        if (size > MAX_PROBE_BODY_BYTES) {
          fail(new Error('loopback GET response exceeds 4 MiB limit'))
          return
        }
        chunks.push(buffer)
      })
      res.on('end', () => {
        if (settled) return
        if (!res.complete) {
          fail(new Error('loopback GET response incomplete'))
          return
        }
        settled = true
        clearTimeout(timer)
        const body = Buffer.concat(chunks, size)
        resolve({
          ok: (res.statusCode ?? 0) >= 200 && (res.statusCode ?? 0) < 300,
          getHeader(name) {
            const value = res.headers[name.toLowerCase()]
            return Array.isArray(value) ? value[0] ?? '' : value ?? ''
          },
          async json() { return JSON.parse(body.toString('utf8')) as unknown },
        })
      })
    })
    // Bound the entire response, including a stalled or slowly streaming body.
    timer = setTimeout(() => fail(new Error(`loopback GET timeout after ${timeoutMs}ms`)), timeoutMs)
    req.on('error', fail)
    req.on('close', () => {
      if (!settled) fail(new Error('loopback GET request closed before completion'))
    })
  })
}
