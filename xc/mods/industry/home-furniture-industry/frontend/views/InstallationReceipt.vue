<template>
  <section class="industry-handover">
    <h2>安装件实物分项点收</h2>
    <p>按原配送交接单核对项目、房间及安装件完整标签；破损、配套件不齐按互斥件/套统计。此回执不是安装竣工验收。</p>
    <form @submit.prevent="load">
      <label>交接单号 <input v-model.trim="dispatch" required maxlength="64" :disabled="busy || !!pending" /></label>
      <button :disabled="busy || !!pending">读取原单</button>
    </form>
    <p v-if="row">{{ row.subject }} · {{ row.source_ref }} · {{ row.receiver }} · 待确认 {{ row.outstanding }} {{ row.unit }}</p>
    <form v-if="row && !pending && Number(row.outstanding)>0" @submit.prevent="submit">
      <label>回执编号 <input v-model.trim="form.code" required maxlength="64" /></label>
      <label>点收凭证 <input v-model.trim="form.evidence" required maxlength="200" /></label>
      <label>实物完整标签 <input v-model.trim="form.label" required maxlength="200" /></label>
      <label>到场量 <input v-model="form.total" required inputmode="numeric" /></label>
      <label>破损量 <input v-model="form.damage" required inputmode="numeric" /></label>
      <label>配套件不齐量 <input v-model="form.incomplete" required inputmode="numeric" /></label>
      <button :disabled="busy">登记并核对原回执</button>
    </form>
    <template v-if="pending">
      <p>原请求待核对：{{ pending.body.code }}。请勿更换编号重复提交。</p>
      <button :disabled="busy" @click="run(s=>reconcile(s))">只读核对原回执</button>
      <button v-if="retry" :disabled="busy" @click="run(s=>send(s))">重试同一请求</button>
    </template>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
  <IndustryHandover v-if="!pending" :key="refresh" mod-id="home-furniture-industry" />
</template>
<script setup>
import { ref, watch } from 'vue'
import IndustryHandover from '@/components/industry/IndustryHandover.vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { buildReceipt, validateDetail, recovery } from './installationReceipt.js'

const empty=()=>({code:'',evidence:'',label:'',total:'',damage:'0',incomplete:'0'})
const dispatch=ref(''), row=ref(), form=ref(empty()), pending=ref(), retry=ref(false)
const busy=ref(false), error=ref(''), message=ref(''), refresh=ref(0)
let active
watch(productReadAccountEpoch,(_,__,cleanup)=>{
  active=new AbortController()
  const scoped=active
  cleanup(()=>scoped.abort())
  dispatch.value=''; row.value=undefined; form.value=empty(); pending.value=undefined
  retry.value=false; busy.value=false; error.value=''; message.value=''; refresh.value++
},{immediate:true,flush:'sync'})
async function request(code,signal,body) {
  const attempt=new AbortController()
  const cancel=()=>attempt.abort(signal.reason)
  signal.addEventListener('abort',cancel,{once:true})
  if(signal.aborted) cancel()
  const timer=setTimeout(()=>attempt.abort(new Error('原账本请求超时，请核对原回执')),15000)
  try{
    const response=await apiFetch('/api/mod/home-furniture-industry/handovers/'+encodeURIComponent(code)+(body?'/receipts':''),{
      signal:attempt.signal,...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})
    })
    if(!response.ok) throw new Error('原账本请求失败（'+response.status+'）')
    const result=await response.json()
    attempt.signal.throwIfAborted()
    return result
  }finally{
    clearTimeout(timer)
    signal.removeEventListener('abort',cancel)
  }
}
async function run(action) {
  if(busy.value) return
  const signal=active.signal
  busy.value=true; error.value=''; message.value=''
  try { await action(signal) }
  catch(e){ if(!signal.aborted) error.value=e instanceof Error?e.message:'操作失败' }
  finally { if(!signal.aborted) busy.value=false }
}
function load(){ return run(async s=>{
  row.value=undefined; form.value=empty()
  const code=dispatch.value
  row.value=validateDetail(await request(code,s),code)
}) }
function submit(){ return run(async s=>{
  pending.value={original:row.value,body:buildReceipt(row.value,form.value)}
  await send(s)
}) }
async function reconcile(s){
  const p=pending.value
  retry.value=false
  const current=validateDetail(await request(p.original.code,s),p.original.code)
  const state=recovery(current,p.original,p.body)
  row.value=current
  if(state==='confirmed'){
    pending.value=undefined; form.value=empty(); refresh.value++
    message.value='原账本回执已核对：'+p.body.code
  }else if(state==='retry'){
    retry.value=true; message.value='原回执尚未查到，允许重试同一请求'
  }else{
    error.value='原单或回执已发生变化，请核对原账本；禁止重复提交'
  }
}
async function send(s){
  const p=pending.value
  retry.value=false
  try{ await request(p.original.code,s,p.body) }
  catch(e){ if(s.aborted) return }
  await reconcile(s)
}
</script>
<style scoped>
.industry-handover{padding:1.25rem}
form{display:flex;flex-wrap:wrap;gap:.75rem;align-items:end;margin:.75rem 0}
label{display:grid;gap:.25rem}
</style>
