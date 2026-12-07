// Build-time entry point for the browser's release-history formatter. No DOM required.
const { readFileSync } = require('node:fs')
require(process.argv[2])
const projection = JSON.parse(readFileSync(0, 'utf8'))
process.stdout.write(JSON.stringify(globalThis.XCReleaseData.productHistory(projection.release_history)))
