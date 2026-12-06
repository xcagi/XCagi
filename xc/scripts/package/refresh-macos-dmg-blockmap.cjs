// The ZIP updater feed remains independent of the finalized DMG bytes.
const { buildBlockMap } = require('../../desktop/node_modules/app-builder-lib/out/targets/blockmap/blockmap')
const dmg = process.argv[2]
buildBlockMap(dmg, 'gzip', `${dmg}.blockmap`)
  .then(info => console.log(`Refreshed DMG blockmap: size=${info.size} sha512=${info.sha512}`))
  .catch(error => {
    console.error(error)
    process.exitCode = 1
  })
