<template>
  <section class="line-receipt">
    <h1>线边标签点收</h1>
    <p>原交接单的“零件号及生产批次”必须完整记录实物预期标签。实际标签逐字核对，不匹配全部记差异；未到场不核销。历史通用回执不代表标签已核验。</p>
    <form @submit.prevent="load">
      <label>交接单号 <input v-model.trim="code" required maxlength="64" :disabled="busy || !!pending" @input="clear" /></label>
      <button :disabled="busy">读取原交接单</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>配送单 {{ detail.source_ref }} · 总装工位 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，已验收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <p v-if="pending">写入尚未确认，请重新读取原编号核对。</p>
      <form v-else-if="detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label>回执编号 <input v-model.trim="form.code" maxlength="64" required /></label>
          <label>原点收凭证号 <input v-model.trim="form.evidence" maxlength="200" required /></label>
          <label>实物完整标签 <input v-model.trim="form.actual" maxlength="160" required /></label>
          <label>实到数量 <input v-model.trim="form.total" inputmode="numeric" required /></label>
          <label v-if="form.actual === detail.subject">其中破损数量 <input v-model.trim="form.damaged" inputmode="numeric" required /></label>
          <label>差异说明或备注 <input v-model.trim="form.note" maxlength="80" /></label>
          <p v-if="form.actual && form.actual !== detail.subject" role="status">标签不符：全部实到量计为差异。</p>
          <p v-if="preview">验收 {{ preview.accepted }}，差异 {{ preview.rejected }} {{ detail.unit }}</p>
          <p v-else>请核对标签、数量及差异说明。</p>
          <label><input v-model="confirmed" type="checkbox" required /> 已核对实物完整标签、数量及原凭证</label>
          <button :disabled="!preview || !confirmed">登记并读回核对</button>
        </fieldset>
      </form>
      <p v-else>数量已确认；差异仍须在原交接工作区办理。</p>
      <h3>原始点收回执</h3>
      <p>标签点收 {{ detail.receipts.filter(e => e.reason.startsWith('LS1|')).length }} 笔，历史普通回执 {{ detail.receipts.filter(e => !e.reason.startsWith('LS1|')).length }} 笔。</p>
      <ul><li v-for="e in detail.receipts" :key="e.code">
        {{ e.code }} · {{ e.evidence }} · 验收 {{ e.accepted }}，差异 {{ e.rejected }} · {{ e.recorded_at }} UTC
        <p v-if="e.reason.startsWith('LS1|')">实物标签 {{ tagged(e).actual }} · {{ tagged(e).matched ? '匹配' : '不匹配' }} · {{ tagged(e).note }}</p>
        <p v-else>历史普通回执：{{ e.reason }}</p>
        <p v-if="e.resolution">已登记处置：{{ e.resolution.evidence }} · {{ e.resolution.note }}</p>
        <p v-else-if="e.rejected !== '0'">差异待处置。</p>
      </li></ul>
    </article>
  </section>
</template>
<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { validateDetail, verifyTag, buildReceipt, receiptMatches } from './lineReceipt.js'
const base = '/api/mod/automotive-components-industry/handovers'
const empty = () => ({code:'',evidence:'',actual:'',total:'',damaged:'0',note:''})
const code=ref(''), detail=ref(null), form=ref(empty()), confirmed=ref(false)
const busy=ref(false), pending=ref(null), error=ref(''), notice=ref('')
let active
const input = () => ({...form.value, damaged: form.value.actual === detail.value?.subject ? form.value.damaged : '0'})
const preview=computed(()=>{try{return buildReceipt(detail.value,input())}catch{return null}})
const tagged=e=>verifyTag(detail.value,e.reason,Number(e.accepted),Number(e.rejected))
watch(form,()=>{confirmed.value=false},{deep:true,flush:'sync'})
function clear(){detail.value=null;form.value=empty();confirmed.value=false;pending.value=null;error.value='';notice.value=''}
async function request(path,signal,body){
  signal.throwIfAborted()
  const res=await apiFetch(base+path,{signal,...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})})
  const data=await res.json();signal.throwIfAborted()
  if(!res.ok)throw Error(typeof data.detail==='string'?data.detail:'请求失败（'+res.status+'）')
  return data
}
async function run(action){
  if(busy.value)return
  const signal=active.signal;busy.value=true;error.value='';notice.value=''
  try{await action(signal)}catch(e){if(!signal.aborted)error.value=e instanceof Error?e.message:'操作失败'}
  finally{if(!signal.aborted)busy.value=false}
}
function load(){
  const target=code.value
  return run(async signal=>{
    confirmed.value=false
    const result=validateDetail(await request('/'+encodeURIComponent(target),signal),target)
    detail.value=result
    if(!pending.value){form.value=empty();return}
    const prior=pending.value
    if(receiptMatches(result,prior.row,prior.body)){pending.value=null;form.value=empty();notice.value='已读回核对原点收凭证'}
    else if(result.receipts.some(e=>e.code===prior.body.code||e.evidence===prior.body.evidence))throw Error('原编号或凭证存在但内容不一致，请核对原记录')
    else{pending.value=null;notice.value='暂未查到原回执，请核对实物和原凭证后决定是否使用原编号重试。'}
  })
}
function submit(){
  const row=detail.value
  if(!row||row.code!==code.value||pending.value||!confirmed.value)return
  return run(async signal=>{
    const body=buildReceipt(row,input()),path='/'+encodeURIComponent(row.code)
    pending.value={row,body};confirmed.value=false
    await request(path+'/receipts',signal,body)
    const result=await request(path,signal)
    if(!receiptMatches(result,row,body))throw Error('原点收凭证读回不一致')
    detail.value=result;form.value=empty();pending.value=null;notice.value='已登记并读回核对原点收凭证'
  })
}
watch(productReadAccountEpoch,(_,__,cleanup)=>{
  active=new AbortController();const scoped=active;cleanup(()=>scoped.abort())
  code.value='';clear();busy.value=false
},{immediate:true,flush:'sync'})
</script>
<style scoped>
.line-receipt{padding:1.25rem;min-width:0}
form,fieldset{display:flex;flex-wrap:wrap;align-items:end;gap:.75rem 1rem;border:0;padding:0;margin:1rem 0}
label{display:grid;gap:.25rem;min-width:0}
input,button{padding:.45rem .6rem;max-width:100%}
li{overflow-wrap:anywhere;margin:.4rem 0}
</style>
