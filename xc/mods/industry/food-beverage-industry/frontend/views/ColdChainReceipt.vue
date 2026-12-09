<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { buildReceipt, validateDetail, recovery } from './coldChainReceipt.js'

const base = '/api/mod/food-beverage-industry/handovers'
const blank = () => ({ code:'', evidence:'', label:'', arrival:'', expiry:'', spec:'', min:'', max:'', actual:'', total:'', damage:'0' })
const code=ref(''), detail=ref(null), form=ref(blank()), confirmed=ref(false)
const pending=ref(null), retryAllowed=ref(false), busy=ref(false), error=ref(''), notice=ref('')
let active
const preview=computed(() => {
  try { return { body:buildReceipt(detail.value,form.value) } }
  catch(e) { return { error:e.message } }
})
function reset() {
  detail.value=null; form.value=blank(); confirmed.value=false; pending.value=null
  retryAllowed.value=false; error.value=''; notice.value=''
}
async function request(path,signal,body) {
  signal.throwIfAborted()
  const res=await apiFetch(base+path,{signal,...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})})
  const data=await res.json()
  signal.throwIfAborted()
  if(!res.ok) throw Error(typeof data.detail==='string'?data.detail:'请求失败（'+res.status+'）')
  return data
}
async function run(action) {
  if(busy.value) return
  const signal=active.signal
  busy.value=true; error.value=''; notice.value=''
  try { await action(signal) }
  catch(e) { if(!signal.aborted) error.value=e instanceof Error?e.message:'请求失败' }
  finally { if(!signal.aborted) busy.value=false }
}
function pathFor(row) { return '/'+encodeURIComponent(row.code) }
function reconcile(result, prior) {
  const status=recovery(result,prior.row,prior.body)
  detail.value=result
  retryAllowed.value=status==='retry'
  if(status==='confirmed') {
    pending.value=null; form.value=blank(); notice.value='已登记并读回原点收凭证'
  } else if(status==='retry') {
    notice.value='原凭证尚未查到且版本未变；仅允许重试同一编号及原请求。'
  } else {
    throw Error('原单版本、身份或凭证冲突，请到原交接工作区人工核对；禁止重新登记。')
  }
}
function load() {
  if(busy.value) return
  const target=code.value
  confirmed.value=false; retryAllowed.value=false
  return run(async signal=>{
    const result=validateDetail(await request('/'+encodeURIComponent(target),signal),target)
    if(pending.value) reconcile(result,pending.value)
    else { detail.value=result; form.value=blank() }
  })
}
async function send(prior,signal) {
  retryAllowed.value=false
  await request(pathFor(prior.row)+'/receipts',signal,prior.body)
  const result=validateDetail(await request(pathFor(prior.row),signal),prior.row.code)
  reconcile(result,prior)
}
function submit() {
  if(busy.value||pending.value||!confirmed.value||detail.value?.code!==code.value) return
  return run(async signal=>{
    const row=detail.value, body=buildReceipt(row,{...form.value})
    pending.value={row,body}; confirmed.value=false
    await send(pending.value,signal)
  })
}
function retry() {
  if(busy.value||!pending.value||!retryAllowed.value) return
  return run(signal=>send(pending.value,signal))
}
watch(productReadAccountEpoch,(_,__,cleanup)=>{
  active=new AbortController()
  const scoped=active
  cleanup(()=>scoped.abort())
  code.value=''; reset(); busy.value=false
},{immediate:true,flush:'sync'})
</script>

<template>
  <section class="cold-chain-receipt">
    <h1>冷链批次到仓点收</h1>
    <p>每次仅登记同批次、同效期、同温度观察条件的货物。标签不符、效期缺失或不晚于到仓日、温度依据或实测缺失、温度超出已批准范围，均将本次数量计为差异；否则按破损计差异。温度上下限及实测由人员依据原始记录录入，无通用默认温度。本页只作点收差异筛查，不代替食品安全判断、质量放行或库存过账。</p>
    <form @submit.prevent="load">
      <label>原交接单号 <input v-model.trim="code" required maxlength="64" :disabled="busy||!!pending" @input="reset" /></label>
      <button :disabled="busy">读取原交接单 / 核对原凭证</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>冷链发运单 {{ detail.source_ref }}；收货冷库 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，已点收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}。</p>
      <div v-if="pending">
        <p>写入结果尚未确认，请先读取原编号核对。离开页面或切换账号前请保留原回单号；本页不跨重启恢复。</p>
        <button type="button" :disabled="busy||!retryAllowed" @click="retry">仅重试原请求</button>
      </div>
      <form v-else-if="Number(detail.outstanding)>0" @submit.prevent="submit">
        <fieldset :disabled="busy" @input="confirmed=false">
          <label>回执编号 <input v-model.trim="form.code" maxlength="64" required /></label>
          <label>到仓回单号（含测温依据） <input v-model.trim="form.evidence" maxlength="200" required /></label>
          <label>实物完整食品及批次标签 <input v-model.trim="form.label" maxlength="200" required /></label>
          <label>实际到仓日期 <input v-model="form.arrival" type="date" required /></label>
          <label>批次有效期（未知留空） <input v-model="form.expiry" type="date" /></label>
          <label>已批准温度依据编号（未知留空） <input v-model.trim="form.spec" maxlength="64" /></label>
          <label>温度下限 (°C) <input v-model.trim="form.min" inputmode="decimal" /></label>
          <label>温度上限 (°C) <input v-model.trim="form.max" inputmode="decimal" /></label>
          <label>到仓实测温度 (°C) <input v-model.trim="form.actual" inputmode="decimal" /></label>
          <label>本次实际到达量 <input v-model.trim="form.total" inputmode="decimal" required /></label>
          <label>其中包装破损量 <input v-model.trim="form.damage" inputmode="decimal" required /></label>
          <p v-if="preview.body">点收 {{ preview.body.accepted }}，差异 {{ preview.body.rejected }} {{ detail.unit }}。原始记录：{{ preview.body.reason }}</p>
          <p v-else>{{ preview.error }}</p>
        </fieldset>
        <label><input v-model="confirmed" type="checkbox" :disabled="busy" required /> 已核对实物、日期、原回单及温度记录</label>
        <button :disabled="busy||!preview.body||!confirmed">登记并读回原凭证</button>
      </form>
      <p v-else>数量已确认，仍需核查差异处置及独立质量、食品安全和仓储审核。</p>
      <h3>原点收回执（含历史通用记录）</h3>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">
        {{ entry.code }} · {{ entry.evidence }} · 点收 {{ entry.accepted }}，差异 {{ entry.rejected }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
        <p v-if="entry.resolution">处置凭证：{{ entry.resolution.evidence }} · {{ entry.resolution.note }}</p>
        <p v-else-if="Number(entry.rejected)>0">差异待处置，请在原成品批次冷链交接工作区办理。</p>
      </li></ul>
    </article>
  </section>
</template>

<style scoped>
.cold-chain-receipt { padding: 1.25rem; min-width: 0; }
form, fieldset { display:flex; flex-wrap:wrap; align-items:end; gap:.75rem 1rem; border:0; padding:0; margin:1rem 0; }
label { display:grid; gap:.25rem; min-width:0; }
input, button { padding:.45rem .6rem; max-width:100%; }
li { overflow-wrap:anywhere; margin:.4rem 0; }
</style>
