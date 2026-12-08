const { createRequire } = require('node:module')
const { resolve } = require('node:path')
const assert = require('node:assert/strict')
const { chromium } = createRequire(resolve('package.json'))('playwright')

async function run() {
  const [base, executablePath] = process.argv.slice(2)
  const browser = await chromium.launch({ executablePath, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    async function session(id) {
      const context = await browser.newContext()
      await context.addCookies([{ name: 'session_id', value: 'mod-session-' + id, url: base }])
      const page = await context.newPage()
      page.setDefaultTimeout(8000)
      await page.goto(base)
      await page.getByRole('heading', { name: 'OA 办公自动化' }).waitFor()
      return page
    }

    const applicant = await session(1)
    const reviewer = await session(5)
    const title = '成都出差交通费报销'
    await applicant.getByLabel('申请类型').selectOption('oa_expense')
    await applicant.getByLabel('费用类别').fill('交通')
    await applicant.getByLabel('费用发生日期').fill('2026-12-08')
    await applicant.getByLabel('报销金额（元）').fill('245.60')
    await applicant.getByLabel('申请标题').fill(title)
    await applicant.getByLabel('事由').fill('客户现场验收往返车费')
    await applicant.getByRole('button', { name: '提交申请', exact: true }).click()
    await applicant.getByRole('button', { name: '查看已提交申请' }).click()
    const detail = applicant.locator('.oa-detail')
    await detail.getByText('245.60', { exact: true }).waitFor()
    const receipt = await detail.locator('dt').filter({ hasText: '申请编号' }).locator('+ dd').innerText()

    await reviewer.getByRole('button', { name: '待我审批' }).click()
    await reviewer.getByRole('button', { name: new RegExp(title) }).click()
    await reviewer.getByLabel('审批意见（驳回时必填）').fill('车票及日期已核对')
    await reviewer.getByRole('button', { name: '同意申请' }).click()
    await reviewer.getByText('已通过申请。', { exact: true }).waitFor()
    await reviewer.getByRole('button', { name: '我已审批' }).click()
    await reviewer.getByRole('button', { name: new RegExp(title) }).click()
    await reviewer.locator('.oa-detail').getByText(receipt, { exact: true }).waitFor()

    await applicant.reload()
    await applicant.getByRole('button', { name: '我的申请' }).click()
    await applicant.getByRole('button', { name: new RegExp(title) }).click()
    await detail.getByText('已通过', { exact: true }).waitFor()
    await detail.getByText('车票及日期已核对', { exact: false }).waitFor()
    await detail.getByText(receipt, { exact: true }).waitFor()
    await applicant.evaluate(() => window.dispose())
    assert.equal(await applicant.locator('#mount').innerHTML(), '')
  } finally {
    await browser.close()
  }
}

run().catch(error => { console.error(error); process.exitCode = 1 })
