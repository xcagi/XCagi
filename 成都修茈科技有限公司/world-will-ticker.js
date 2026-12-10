/** XCAGI 客户价值摘要：复用公开行动看板，不推断生产发布状态。 */
;(function () {
'use strict'
function customerValue() {
  'use strict';
  // A record identifies an area of work, not a measured outcome or production delivery.
  var topics=[
    ['privacy','数据安全与权限','关注企业信息的使用范围、访问控制与安全防护。',/隐私|密钥|越权|权限|鉴权|授权|租户|私有通知|数据隔离|security|privacy|auth\b|permission|tenant|secret/i],
    ['support','咨询与客户服务','关注咨询接待、企业需求对接和售后沟通。',/在线咨询|接待|售后|客户服务|客服|工单|邀请码|需求接入|consultation|reception|customer.service|support.ticket/i],
    ['billing','费用与账单','关注费用记录、预算控制和支付核对。',/账单|计费|充值|支付|退款|对账|额度|预算|成本|billing|payment|refund|quota|budget/i],
    ['business','业务单据与库存','关注订单、库存、考勤及日常业务单据处理。',/库存|出库|入库|订单|单据|考勤|报表|发货|出货|商品|excel|\berp\b|inventory|invoice|attendance/i],
    ['knowledge','企业知识与工作记忆','关注企业资料查询、知识检索与工作上下文的延续。',/知识库|知识检索|记忆|文档检索|\brag\b|knowledge|memory|retrieval/i],
    ['mobile','电脑与手机协同','关注跨设备访问、消息通知及移动办公体验。',/移动端|手机|多端|设备同步|推送|通知|android|ios\b|mobile|flutter|push.token/i],
    ['release','安装与软件更新','关注安装、版本更新和设备兼容性。',/安装包|安装状态|安装|版本发布|升级|下载|打包|签名|公证|release|installer|deployment|macos|windows/i],
    ['recovery','工作中断与恢复','关注异常中断后任务能否安全接续，避免重复处理。',/恢复|重启|断网|中断|幂等|recovery|resume|retry/i],
    ['performance','使用速度与稳定性','关注操作响应、资源使用与日常运行稳定性。',/性能|卡顿|延迟|超时|缓存|内存|稳定性|performance|latency|timeout|cache/i],
    ['workflow','任务执行与协作','关注任务分配、执行流程及工作结果的记录。',/任务|调度|派工|执行|工作流|agent|runtime|orchestrator|workflow|conversation/i],
    ['market','业务模块与员工扩展','关注业务模块、AI 员工与扩展能力的使用体验。',/商店|市场|模块|插件|员工|modstore|marketplace|plugin|employee/i],
    ['website','官网与产品体验','关注产品信息、页面操作及获取服务的便利性。',/官网|首页|页面|布局|导航|产品体验|website|homepage|navigation|ui\b/i]
  ];
  var githubRef=/^https:\/\/github\.com\/xcagi\/XCagi\/(pull|issues)\/([1-9]\d*)$/;
  function stamp(s){if(typeof s!=='string'||!/^\d{4}-\d{2}-\d{2}T/.test(s))return null;var n=Date.parse(s);return Number.isFinite(n)?n:null;}
  function classify(s){if(typeof s!=='string'||/system\s*prompt|你的任务是|内部提示词|PRIVATE KEY/i.test(s))return null;return topics.find(function(t){return t[3].test(s);})||null;}
  function group(items,mode){
    var groups=new Map(),seen=new Set(),omitted=0;
    items.forEach(function(it){
      if(!it||typeof it!=='object')return;
      var m=typeof it.href==='string'&&it.href.match(githubRef),date=stamp(it.updated_at);
      var qualifies=mode==='updates'?it.kind==='PR'&&it.status==='merged'&&it.source==='github_recent_updates':it.kind===(mode==='issues'?'patch':'update')&&it.status==='open';
      if(!qualifies||!m||m[1]!== (mode==='updates'?'pull':'issues')||!Number.isSafeInteger(it.number)||Number(m[2])!==it.number||date===null||seen.has(it.href))return;
      seen.add(it.href);
      var t=classify(it.title);if(!t){omitted++;return;}
      var g=groups.get(t[0]);if(!g){g={key:t[0],title:t[1],description:t[2],count:0,date:date,href:it.href};groups.set(t[0],g);}
      g.count++;if(date>g.date){g.date=date;g.href=it.href;}
    });
    return {items:Array.from(groups.values()).sort(function(a,b){return b.date-a.date;}),omitted:omitted};
  }
  function project(data){
    if(!data||data.source!=='github_issues'||data.trajectory_source!=='github_recent_updates'||!Array.isArray(data.trajectory)||!data.goals||!Array.isArray(data.goals.items)||!data.breakpoints||!Array.isArray(data.breakpoints.items))return null;
    return {stale:data.stale===true,trajectoryUnavailable:data.trajectory_status==='unavailable',updates:group(data.trajectory,'updates'),plans:group(data.goals.items,'plans'),issues:group(data.breakpoints.items,'issues')};
  }
  function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
  function cards(g,mode,limit,sourceLinks){
    var state={updates:'研发更新，尚不代表正式上线',plans:'计划方向，交付时间未确定',issues:'待改进，尚未确认解决'}[mode];
    var html=g.items.slice(0,limit).map(function(it){
      var date=new Date(it.date).toLocaleDateString('zh-CN',{timeZone:'Asia/Shanghai'});
      return '<article class="customer-value-card"><h3>'+esc(it.title)+'</h3><p>'+esc(it.description)+'</p><p class="customer-value-state">'+state+' · '+it.count+' 项 · 记录更新 '+esc(date)+'</p>'+
        (sourceLinks?'<a class="customer-value-source" href="'+esc(it.href)+'" target="_blank" rel="noopener noreferrer">查看最近一项技术依据</a>':'')+'</article>';
    }).join('');
    var omitted=g.omitted;g.items.slice(limit).forEach(function(it){omitted+=it.count;});
    if(!html)html='<p class="customer-value-empty">暂无可归类的公开记录。</p>';
    if(omitted)html+='<p class="customer-value-empty">另有 '+omitted+' 项未在此摘要展示，可查阅完整技术记录。</p>';
    return '<div class="customer-value-grid">'+html+'</div>';
  }
  function renderHome(data,message){
    var view=project(data),note=message||(!view?'产品进展暂未同步。':view.trajectoryUnavailable?(view.stale?'问题与改进清单暂未刷新；最近研发动态暂未同步，稍后自动重试。':'最近研发动态暂未同步；完整问题与改进清单仍可查看，稍后自动重试。'):view.stale?'数据暂未刷新，以下为最近已核验的研发记录。':'根据真实研发记录归类，非正式上线公告。');
    return '<section class="world-will customer-value-board" aria-label="产品持续进化"><p class="customer-value-note">'+esc(note)+'</p>'+(view&&!view.trajectoryUnavailable?cards(view.updates,'updates',3,false):'')+'<p class="customer-value-links"><a href="/world-will#product-progress">查看产品成长与改进计划</a> · <a href="/download/releases">查看版本更新</a></p></section>';
  }
  function renderHall(data,root){
    if(!root)return;var view=project(data);
    if(!view){root.innerHTML='<p class="customer-value-empty">产品进展暂未同步，请以版本更新和已确认的交付范围为准。</p>';return;}
    root.innerHTML='<p class="customer-value-note">'+(view.trajectoryUnavailable?(view.stale?'问题与改进清单暂未刷新；最近研发动态暂未同步，稍后自动重试。':'最近研发动态暂未同步；问题与改进清单已同步，可从下方链接查看完整清单，稍后自动重试。'):view.stale?'数据暂未刷新，以下为最近已核验的研发记录。':'根据真实研发记录归类。研发更新、改进计划与待解决问题分别展示，不代表已上线。')+'</p>'+(view.trajectoryUnavailable?'':'<h3>近期产品改进</h3>'+cards(view.updates,'updates',6,true))+'<h3>产品发展计划</h3>'+cards(view.plans,'plans',6,true)+'<h3>待改进事项</h3>'+cards(view.issues,'issues',6,true)+'<p class="customer-value-links"><a href="/download/releases">版本更新</a> · <a href="/verify.html">能力验证</a> · <a href="/download/breakpoints">查看完整已知问题</a> · <a href="/download/goals">查看完整改进计划</a></p>';
  }
  var roles={'site-content-editor':'产品内容维护','user-customer-service-officer':'客户服务','intake-dispatcher':'企业需求对接','top-architect':'产品技术设计','payment-billing-reconciler':'费用与账单核对','deploy-release-officer':'产品更新与交付','test-qa-runner':'产品质量检查','ecosystem-partner-onboard-officer':'商务与生态合作','daily-orchestrator':'工作安排与协调','employee-interview-assistant':'员工能力与需求整理','doc-knowledge-curator':'产品资料维护','security-secrets-guard':'数据与访问安全'};
  function renderTeam(data,current,root){
    if(!root)return;var unique=new Set(),labels=[];
    (data&&Array.isArray(data.departments)?data.departments:[]).forEach(function(dept){
      (Array.isArray(dept.employees)?dept.employees:[]).forEach(function(employee){
        var id=employee&&employee.employee_id;if(typeof id!=='string'||unique.has(id))return;unique.add(id);if(Object.prototype.hasOwnProperty.call(roles,id))labels.push(roles[id]);
      });
    });
    root.innerHTML='<p class="customer-value-note">'+(unique.size?'已登记 '+unique.size+' 名正式 AI 员工。':'团队名册待同步。')+' 团队登记不代表客户业务已经完成，实际运行状态见技术记录。</p>'+(labels.length?'<ul class="customer-value-roles">'+labels.map(function(x){return '<li>'+esc(x)+'</li>';}).join('')+'</ul>':'')+'<p class="customer-value-links"><a href="/solutions.html#online-consultation">联系团队，讨论企业需求</a></p>';
  }
  return {project:project,renderHome:renderHome,renderHall:renderHall,renderTeam:renderTeam};
}
var api=customerValue()
window.XCAGICustomerValue=api
// Display-only illustration: deterministic per minute, independent of actual employee records.
function demoWorkingCount(now){
  var slot=Math.floor(now/60000);
  var hash=Math.imul(slot^(slot>>>16),0x45d9f3b);
  return 5+2*((hash>>>16)&3)+(slot&1);
}
// World Will shares its existing data refresh; the demo count has its own clock.
if(document.querySelector('[data-customer-hall]')){
  function refreshDemoCount(){
    var count=document.querySelector('#hall-demo-working');
    if(count)count.textContent=String(demoWorkingCount(Date.now()));
  }
  refreshDemoCount();
  if(typeof window.setInterval==='function')window.setInterval(refreshDemoCount,1000);
  return;
}
var lastHtml=''
function mount(html){
 var slot=document.querySelector('[data-world-will-mount]'),header=document.querySelector('header.site-header')
 if(!(slot||header))return
 var existing=document.querySelector('.customer-value-board')
 if(existing&&html===lastHtml)return
 if(existing){existing.outerHTML = html}else if(slot){slot.insertAdjacentHTML('afterbegin',html)}else{header.insertAdjacentHTML('afterend',html)}
 lastHtml=html
}
function refresh(){
 var delay=60000
 fetch('/api/public/action-board?source=github',{cache:'no-store'}).then(function(res){if(!res.ok)throw Error('board unavailable');return res.json()}).then(function(payload){
 var data=payload&&payload.data
 if(!payload||payload.ok!==true||!api.project(data))throw Error('customer progress unavailable')
 if(data.stale)delay=30000
 mount(api.renderHome(data))
 }).catch(function(){delay=30000;mount(api.renderHome(null,'产品进展暂未同步，请查阅版本更新。'))}).finally(function(){window.setTimeout(refresh, delay)})
}
mount(api.renderHome(null,'正在同步产品进展…'))
refresh()
})()
