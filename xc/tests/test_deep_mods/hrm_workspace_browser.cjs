const assert = require('node:assert/strict')
const { createRequire } = require('node:module')
const { resolve } = require('node:path')
const frontend = createRequire(resolve(process.cwd(), 'package.json'))
const { chromium } = frontend('playwright')

async function run() {
  const [base, executablePath] = process.argv.slice(2)
  const browser = await chromium.launch({
    executablePath, args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu'],
  })
  try {
    const page = await browser.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    page.setDefaultTimeout(6000)
    await page.context().addCookies([{name: 'session_id', value: 'mod-session-1', url: base}])
    await page.goto(base)
    const click = name => page.getByRole('button', {name, exact: true}).click()
    const fill = (name, value) => page.getByLabel(name, {exact: true}).fill(value)
    const confirm = () => page.getByRole('checkbox').check()
    const record = page.getByRole('row').filter({hasText: 'HR-E2E-001'})

    await click('登记入职')
    await fill('姓名', '验收员工')
    await fill('工号', 'HR-E2E-001')
    await fill('部门', '业务部')
    await fill('岗位', '专员')
    await fill('登记事由', '入职手续已完成')
    await click('保存入职记录')
    assert.equal(await page.getByRole('checkbox').evaluate(input => input.validity.valueMissing), true)
    await confirm()
    await click('保存入职记录')
    await record.getByRole('cell', {name: '在职', exact: true}).waitFor()

    await click('验收员工')
    await click('登记调岗')
    await fill('新部门', '交付部')
    await fill('新岗位', '项目经理')
    await fill('登记事由', '岗位调整已确认')
    await confirm()
    await click('保存调岗记录')
    await record.getByRole('cell', {name: '项目经理'}).waitFor()

    await click('验收员工')
    await click('登记离职')
    await fill('登记事由', '工作交接已完成')
    await confirm()
    await click('保存离职记录')
    await record.getByRole('cell', {name: '已离职'}).waitFor()

    await page.reload()
    await fill('搜索员工', 'HR-E2E-001')
    await click('查询')
    await page.getByLabel('在职状态').selectOption('active')
    await page.getByText('没有符合条件的员工。').waitFor()
    await page.getByLabel('在职状态').selectOption('departed')
    await click('验收员工')
    const events = page.locator('.hrm-workspace ol li')
    await events.filter({hasText:'入职手续已完成'}).waitFor()
    assert.equal(await events.count(), 3)
    assert.match(await events.nth(0).innerText(), /离职[\s\S]*工作交接已完成/)
    assert.match(await events.nth(1).innerText(), /调岗[\s\S]*交付部[\s\S]*项目经理/)
    assert.match(await events.nth(2).innerText(), /入职[\s\S]*业务部[\s\S]*专员/)
    assert.equal(await page.getByRole('button', {name:'登记离职'}).count(), 0)
    await page.evaluate(() => window.dispose())
    assert.equal(await page.locator('#mount').innerHTML(), '')
    assert.deepEqual(errors, [])
  } finally {
    await browser.close()
  }
}

run().catch(error => { console.error(error); process.exitCode = 1 })
