// No dependencies. Run with node from any working directory.
import { readFileSync, writeFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const site = fileURLToPath(new URL('../', import.meta.url))
const template = readFileSync(join(site, 'partials/header.html'), 'utf8').trim()
const begin = '<!-- BEGIN GENERATED SITE NAVIGATION -->'
const end = '<!-- END GENERATED SITE NAVIGATION -->'
const pages = ['index','about','cases','developer','download','download-breakpoints','download-goals','download-releases','news','pricing','services','solutions','verify','visualization','world-will']
const check = process.argv.includes('--check')
let failed = false
const report = (message) => { console.error(message); failed = true }
for (const file of readdirSync(site).filter(file => file.endsWith('.html'))) {
  const path = join(site, file)
  const source = readFileSync(path, 'utf8')
  const page = file.slice(0, -5)
  const left = source.indexOf(begin)
  const right = source.indexOf(end)
  if (!pages.includes(page)) {
    if (left !== -1 || /<(?:header|nav)\b[^>]*(?:class="(?:site-header|case-nav|header-nav|mobile-menu)"|id="(?:main-nav|mobile-menu)")/i.test(source)) report(file + ': unexpected independent site navigation; register it in the shared generator')
    continue
  }
  if (left < 0 || right < left || source.indexOf(begin, left + begin.length) !== -1 || source.indexOf(end, right + end.length) !== -1) {
    report(file + ': missing or repeated navigation projection'); continue
  }
  const key = ({ index: 'product', services: 'product', 'download-releases': 'evolution' })[page] || page
  const state = page === 'services' ? 'location' : 'page'
  const generated = template.replace(/<a\b[^>]*>/g, (tag) => {
    if (!tag.includes('data-nav="' + key + '"')) return tag
    const active = tag.includes('class="') ? tag.replace('class="', 'class="active ') : tag.replace('<a ', '<a class="active" ')
    return active.replace(/>$/, ' aria-current="' + state + '">')
  })
  const expected = source.slice(0, left) + begin + '\n' + generated + '\n' + end + source.slice(right + end.length)
  const outside = source.slice(0,left) + source.slice(right + end.length)
  if (/<(?:header|nav)\b[^>]*(?:class="(?:site-header|case-nav|header-nav|mobile-menu)"|id="(?:main-nav|mobile-menu)")/i.test(outside)) report(file + ': independent navigation outside generated block')
  if (!/href="\/partials\/navigation\.css(?:\?[^"]*)?"/.test(outside) || !/src="\/partials\/loader\.js(?:\?[^"]*)?"/.test(outside)) report(file + ': missing shared navigation CSS or interaction')
  // The existing main.js owns the idempotent public XiaoC bootstrap.
  const assistantBoots = outside.match(/<script\b[^>]*\bsrc="(?:\.\/|\/)main\.js(?:\?[^"]*)?"/g) || []
  if (assistantBoots.length !== 1) report(file + ': expected exactly one shared public assistant bootstrap (main.js)')
  if (source !== expected) {
    if (check) report(file + ': generated navigation drift; run node partials/sync-navigation.mjs')
    else writeFileSync(path, expected)
  }
}
for (const page of pages) {
  if (!readdirSync(site).includes(page + '.html')) report(page + ': registered page missing')
}
if (failed) process.exitCode = 1
else console.log('Shared website navigation: ' + pages.length + ' pages ' + (check ? 'checked' : 'synchronized'))
