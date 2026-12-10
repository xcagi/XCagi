import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import test from 'node:test'
import vm from 'node:vm'

const script = readFileSync(new URL('../../world-will.js', import.meta.url), 'utf8')
const roster = JSON.parse(script.match(/^var PUBLIC_HALL_ROSTER = (.+)$/m)[1])
// 00:05 in Beijing, still the previous calendar day in UTC.
const now = '2026-12-07T16:05:00Z'
const today = '2026-12-08'
const yesterday = '2026-12-07'

function hall(fields = {}) {
  const employees = roster.flatMap(dept => dept.employees)
  return {
    day: today, generated_at: now, departments: roster, employees,
    counts: { roster: employees.length, working: 3, alert: 1, idle: 8 }, feed: [],
    ...fields,
  }
}

async function openHall(responses, clock = now) {
  const elements = Object.fromEntries(['ww-meta', 'ww-sum', 'hall-report-title', 'hall-report',
    'hall-feed', 'hall-ai-driver', 'hall-goals'].map(id => [id, {
    innerHTML: '', textContent: '', querySelectorAll: () => [], addEventListener() {},
  }]))
  class Clock extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])) }
    static now() { return Date.parse(clock) }
  }
  const refresh = []
  vm.runInNewContext(script, {
    Date: Clock, Intl, window: { setInterval: callback => refresh.push(callback) },
    document: { getElementById: id => elements[id] },
    fetch: async url => ({ ok: !!responses[url], json: async () => responses[url] }),
  })
  await setImmediate()
  return { ...elements, async refreshAt(time) {
    clock = time
    await Promise.all(refresh.map(callback => callback()))
  } }
}

test('current hall keeps live counts and labels independently dated records', async () => {
  const page = await openHall({ '/api/public/company-hall': { ok: true, data: hall({
    feed: [
      { text: '当日执行回执', occurred_at: now, day: yesterday },
      { text: '历史行动', day: '2026-11-27', ts: '09:00' },
    ],
  }) } })
  assert.equal(page['hall-report-title'].textContent, '今日战报')
  assert.match(page['ww-sum'].innerHTML, /<strong>3<\/strong><span>真实工作中/)
  assert.match(page['hall-feed'].innerHTML, /今天/)
  assert.match(page['hall-feed'].innerHTML, /2026-11-27/)
  assert.doesNotMatch(page['hall-feed'].innerHTML, /仅有历史记录/)
})

test('a fresh snapshot built from an older business day keeps independent current receipts', async () => {
  const page = await openHall({
    '/api/public/company-hall': { ok: true, data: hall({
      day: '2026-11-27', day_stale: true,
      ai_driver: { state_label: '已巡检', last_checked_at: now },
      feed: [{ occurred_at: now, text: '当日执行回执' }],
    }) },
    '/api/public/action-board?source=github': { ok: true, data: {
      source: 'github_issues', goals: { items: [{ number: 7, title: '实际目标' }] },
    } },
  })
  assert.match(page['ww-meta'].innerHTML, /业务日 2026-12-08 · 来源业务日 2026-11-27/)
  assert.match(page['ww-sum'].innerHTML, /<strong>—<\/strong><span>真实工作中/)
  assert.match(page['hall-feed'].innerHTML, /当日执行回执/)
  assert.match(page['hall-ai-driver'].innerHTML, /已巡检/)
  assert.match(page['hall-goals'].innerHTML, /实际目标/)
})

test('a cached hall from before Beijing midnight does not populate today’s counters', async () => {
  const beforeMidnight = '2026-12-07T15:59:00Z'
  const page = await openHall({ '/download-company-hall.json': hall({
    day: yesterday, generated_at: beforeMidnight,
    feed: [{ day: yesterday, text: '昨日记录' }],
  }) }, beforeMidnight)
  assert.equal(page['hall-report-title'].textContent, '今日战报')
  await page.refreshAt(now)
  assert.equal(page['hall-report-title'].textContent, '今日运行状态待同步')
  assert.match(page['hall-feed'].innerHTML, /仅有历史记录/)
  assert.match(page['hall-feed'].innerHTML, /昨日记录/)
  assert.doesNotMatch(page['hall-report'].innerHTML, /最忙部门/)
})

test('legacy action-board fallback retains each event date and never supplies live counts', async () => {
  const page = await openHall({ '/download-action-board.json': {
    day: '2026-11-27', generated_at: now,
    trajectory: [{ day: '2026-11-26', ts: '08:00', title: '原始记录' }],
  } })
  assert.match(page['ww-meta'].innerHTML, /业务日 2026-12-08 · 来源业务日 2026-11-27/)
  assert.match(page['hall-feed'].innerHTML, /2026-11-26/)
  assert.match(page['hall-feed'].innerHTML, /仅有历史记录/)
  assert.equal(page['hall-report-title'].textContent, '今日运行状态待同步')
})

test('missing projections show the current business day and an unavailable feed', async () => {
  const page = await openHall({})
  assert.match(page['ww-meta'].innerHTML, /业务日 2026-12-08/)
  assert.match(page['hall-feed'].innerHTML, /公开行动记录待同步/)
  assert.doesNotMatch(page['hall-feed'].innerHTML, /今日（—）/)
})

test('the current model driver only identifies an employee from the formal roster', async () => {
  const responses = driver => ({ '/api/public/company-hall': { ok: true, data: hall({ ai_driver: driver }) } })
  const retired = { employee_id: 'llm-ops-engineer', name: 'LLM 运维工程师' }
  for (const response of [{}, responses(retired), responses({ name: 'LLM 运维工程师' })]) {
    const page = await openHall(response)
    assert.doesNotMatch(page['hall-ai-driver'].innerHTML, /llm-ops-engineer|LLM 运维工程师/)
    assert.match(page['hall-ai-driver'].innerHTML, /岗位待同步/)
  }
  const active = { employee_id: 'daily-orchestrator', name: '模型运行监控', state_label: '已巡检' }
  const page = await openHall(responses(active))
  assert.match(page['hall-ai-driver'].innerHTML, /daily-orchestrator/)
  assert.match(page['hall-ai-driver'].innerHTML, /模型运行监控/)
  assert.match(page['hall-ai-driver'].innerHTML, /已巡检/)
})

const customerScript=readFileSync(new URL('../../world-will-ticker.js',import.meta.url),'utf8')
function customerApi(){
  const window={}
  vm.runInNewContext(customerScript,{window,document:{querySelector:()=>({})}})
  return window.XCAGICustomerValue
}
function valueRec(number,kind,status,title){
  return {number,kind,status,title,source:'github_recent_updates',href:'https://github.com/xcagi/XCagi/'+(kind==='PR'?'pull/':'issues/')+number,updated_at:'2026-12-07T15:00:00Z'}
}
function customerBoard(){
  const r=valueRec
  return {source:'github_issues',trajectory_source:'github_recent_updates',trajectory:[
    r(1,'PR','merged','fix: 任务恢复 #123 <script>raw</script>'),
    r(2,'PR','closed','库存'),r(3,'PR','open','支付'),r(4,'PR','merged','unknownXYZ'),
    r(5,'PR','merged','咨询接待'),r(5,'PR','merged','咨询接待'),
    {...r(9,'PR','merged','权限'),href:'javascript:alert(1)'}],
    goals:{items:[r(6,'update','open','企业知识库 RAG')]},
    breakpoints:{items:[r(7,'patch','open','越权权限')]}}
}
test('customer value projection uses bounded factual topics, not raw titles or unproven completion',()=>{
  const api=customerApi(),data=customerBoard(),p=api.project(data),root={}
  assert.equal(p.updates.items.length,2)
  assert.equal(p.updates.omitted,1)
  assert.equal(p.updates.items[0].count,1)
  assert.equal(p.plans.items[0].key,'knowledge')
  assert.equal(p.issues.items[0].key,'privacy')
  assert.equal(api.project({source:'digest'}),null)
  assert.match(api.renderHome(data),/研发更新，尚不代表正式上线/)
  assert.doesNotMatch(api.renderHome(data),/#123|<script>|unknownXYZ|javascript:|支付/)
  api.renderHall(data,root)
  assert.match(root.innerHTML,/计划方向，交付时间未确定/)
  assert.match(root.innerHTML,/待改进，尚未确认解决/)
  assert.match(root.innerHTML,/查看完整已知问题/)
  assert.doesNotMatch(root.innerHTML,/#123|<script>|javascript:|RAG/)
})
test('an unavailable recent-activity feed does not hide complete issue lists',()=>{
  const api=customerApi(),data={...customerBoard(),trajectory_status:'unavailable',trajectory:[]},root={}
  const projected=api.project(data)
  assert.equal(projected.trajectoryUnavailable,true)
  assert.equal(projected.plans.items.length,1)
  api.renderHall(data,root)
  assert.match(root.innerHTML,/最近研发动态暂未同步/)
  assert.match(root.innerHTML,/产品发展计划/)
  assert.match(root.innerHTML,/待改进事项/)
  assert.match(root.innerHTML,/下方链接查看完整清单/)
  assert.doesNotMatch(root.innerHTML,/近期产品改进/)
  assert.match(api.renderHome(data),/最近研发动态暂未同步/)
  const stale={...data,stale:true}
  api.renderHall(stale,root)
  assert.match(root.innerHTML,/问题与改进清单暂未刷新/)
  assert.match(api.renderHome(stale),/最近研发动态暂未同步/)
  assert.doesNotMatch(root.innerHTML,/清单已同步|近期产品改进/)
})

test('hall goals preserve live items and disclose missing recent activity',async()=>{
  const data={...customerBoard(),trajectory_status:'unavailable',trajectory:[]}
  const page=await openHall({'/api/public/action-board?source=github':{ok:true,data}})
  assert.match(page['hall-goals'].innerHTML,/Issue 清单已同步 · 最近动态暂缓/)
  assert.match(page['hall-goals'].innerHTML,/共 1 条开放/)
  assert.match(page['hall-goals'].innerHTML,/企业知识库 RAG/)
  assert.match(page['hall-goals'].innerHTML,/https:\/\/github.com\/xcagi\/XCagi\/issues\/6/)
})

const downloadScript=readFileSync(new URL('../../download-action-board.js',import.meta.url),'utf8')
for(const boardKey of ['goals','breakpoints']){
  test('download '+boardKey+' renders all items while recent activity is unavailable',async()=>{
    for(const stale of [false,true]){
      const elements=Object.fromEntries(['board-meta','board-sum','board-list'].map(id=>[id,{innerHTML:'',textContent:''}]))
      const delays=[],requests=[]
      const items=Array.from({length:14},(_,i)=>({number:i+1,title:'真实工单 '+(i+1)}))
      const payload={ok:true,data:{source:'github_issues',generated_at:now,trajectory_status:'unavailable',stale,[boardKey]:{items}}}
      vm.runInNewContext(downloadScript,{
        Date,window:{setTimeout:(_,delay)=>delays.push(delay)},
        document:{readyState:'complete',body:{getAttribute:key=>key==='data-board'?boardKey:'patch'},getElementById:id=>elements[id]},
        fetch:async url=>{requests.push(url);return {ok:true,headers:{get:()=> 'application/json'},json:async()=>payload}},
      })
      await setImmediate()
      assert.deepEqual(requests,['/api/public/action-board?source=github'])
      assert.match(elements['board-meta'].textContent,stale?/同步暂缓 · 最近已验证数据/:/Issue 清单已同步 · 最近动态暂缓/)
      assert.match(elements['board-meta'].textContent,/共 14 条开放/)
      assert.equal((elements['board-list'].innerHTML.match(/class="progress-item"/g)||[]).length,14)
      assert.match(elements['board-list'].innerHTML,/真实工单 14/)
      assert.deepEqual(delays,[stale?30000:60000])
    }
  })
}
test('customer summaries disclose stale or absent evidence and team roster does not invent live work',()=>{
  const api=customerApi(),root={}
  assert.match(api.renderHome(null),/产品进展暂未同步/)
  assert.match(api.renderHome({...customerBoard(),stale:true}),/数据暂未刷新/)
  api.renderHall(null,root)
  assert.match(root.innerHTML,/产品进展暂未同步/)
  const team={counts:{roster:1,working:1},departments:[{employees:[{employee_id:'user-customer-service-officer',activity:'PR #999'}]}]}
  api.renderTeam(team,false,root)
  assert.match(root.innerHTML,/已登记 1 名正式 AI 员工/)
  assert.match(root.innerHTML,/实际运行状态见技术记录/)
  assert.doesNotMatch(root.innerHTML,/PR #999|user-customer-service-officer|正在工作/)
  const previous=root.innerHTML
  api.renderTeam(team,true,root)
  assert.equal(root.innerHTML,previous)
})

test('the labeled hall demo changes each minute independently of the live API',()=>{
  let clock=Date.parse(now),tick,delay
  const count={textContent:''}
  class Clock extends Date { static now(){return clock} }
  vm.runInNewContext(customerScript,{
    Date:Clock,window:{setInterval(callback,ms){tick=callback;delay=ms}},
    document:{querySelector:selector=>selector==='#hall-demo-working'?count:selector==='[data-customer-hall]'?{}:null},
  })
  assert.equal(delay,1000)
  const initial=count.textContent
  clock+=30000;tick();assert.equal(count.textContent,initial)
  const seen=new Set([Number(initial)])
  for(let i=0;i<240;i++){
    const previous=count.textContent
    clock+=60000;tick()
    assert.match(count.textContent,/^(?:[5-9]|1[0-2])$/)
    assert.notEqual(count.textContent,previous)
    seen.add(Number(count.textContent))
  }
  assert.equal(seen.size,8)
  const markup=readFileSync(new URL('../../world-will.html',import.meta.url),'utf8')
  assert.match(markup,/工作状态演示：<strong id="hall-demo-working">—<\/strong> 名 AI 员工（模拟数据，非实时在岗统计）/)
})
