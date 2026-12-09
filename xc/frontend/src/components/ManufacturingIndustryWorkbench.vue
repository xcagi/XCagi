<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api, primeCsrfCookie } from '@/api/core'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

type Field = { key: string; label: string; kind: 'text' | 'int' | 'decimal' | 'date'; optional?: boolean; initial?: string }
type Operation = { key: string; title: string; fields: Field[]; get?: boolean; evidence?: boolean; rows?: { key: string; fields: Field[] } }
const props = defineProps<{ modId: string; title: string }>()
const field = (key: string, label: string, kind: Field['kind'] = 'text', initial?: string, optional = false): Field => ({ key, label, kind, initial, optional })
const product = field('product_id', 'ERP 产品 ID', 'int')
const batch = field('batch_no', '批次号')
const asOf = field('as_of', '业务日期', 'date')
const material: Operation = { key: 'material-plan', title: '配方 / 用料计划', fields: [field('reference_output','基准产量','decimal'),field('target_output','目标产量','decimal')], rows: { key: 'lines', fields: [product,field('unit','单位'),field('quantity','基准用量','decimal')] } }
const trace: Operation = { key: 'batch-evidence', title: 'ERP 批次流水证据', fields: [product,batch], get: true }
const expiry: Operation = { key: 'expiry-candidates', title: '效期优先库存候选', fields: [product,field('warehouse_id','仓库 ID','int'),field('quantity','需求量','decimal'),field('unit','单位'),asOf] }
const gaps = (fields: Field[]): Operation => ({ key:'evidence-gaps', title:'资料完整性检查', evidence:true, fields:[asOf,...fields.map(f=>({...f,optional:true}))] })
const formula = field('formula_revision_id','配方版本记录 ID')
const quality = field('quality_record_id','质量记录 ID')
const ops: Record<string, Operation[]> = {
  'chemical-materials-industry': [material,trace,gaps([batch,formula,field('sds_document_id','SDS 安全资料 ID'),field('warehouse_review_id','仓储审核 ID')])],
  'food-beverage-industry': [material,trace,expiry,gaps([batch,formula,field('ingredient_trace_id','原料追溯记录 ID'),quality,field('expire_date','有效期','date')])],
  'textile-apparel-industry': [{key:'variant-plan',title:'款色码 SKU 计划',fields:[field('style','款式编码')],rows:{key:'variants',fields:[field('color','颜色编码'),field('size','尺码编码'),field('quantity','数量','int')]}},material],
  'pharma-medical-industry': [trace,expiry,gaps([batch,quality,field('release_review_id','放行审核 ID'),field('trace_record_id','追溯记录 ID'),field('expire_date','有效期','date')])],
  'packaging-printing-industry': [{key:'production-estimate',title:'印刷报价及设备工时估算',fields:[field('quantity','成品数量','int'),field('pieces_per_sheet','每张拼版数','int'),field('waste_sheets','损耗张数','int','0'),field('paper_cost_per_sheet','纸张单价','decimal'),field('press_cost_per_sheet','每张印刷成本','decimal'),field('finishing_cost_per_piece','单件后道成本','decimal'),field('setup_cost','开机准备成本','decimal'),field('setup_minutes','准备分钟','int'),field('sheets_per_hour','每小时印张数','int'),field('markup_percent','成本加价率 (%)','decimal','0')]}, {key:'delivery-cost-review',title:'完结交付成本复核',fields:[field('handover_code','原交接单号'),field('source_ref','印刷生产单号'),field('revision','预期交接版本（可选）','int',undefined,true),field('planned_cost','计划成本（元）','decimal'),field('actual_cost','凭证所载实际成本（元）','decimal'),field('cost_evidence_ref','成本凭证编号')]}],
  'home-furniture-industry': [{key:'material-estimate',title:'尺寸及板材封边用量',fields:[field('allowance_percent','损耗余量 (%)','decimal','0')],rows:{key:'parts',fields:[field('part_code','部件编码'),field('length_mm','长度 (mm)','decimal'),field('width_mm','宽度 (mm)','decimal'),field('quantity','数量','int'),field('length_edges','长度边封边数','int','0'),field('width_edges','宽度边封边数','int','0')]}}]
}
const operations = computed(() => ops[props.modId] ?? [])
const selected = ref('')
const operation = computed(() => operations.value.find(item=>item.key===selected.value) ?? operations.value[0])
const values = ref<Record<string,string>>({})
const rows = ref<Record<string,string>[]>([])
const result = ref<unknown>(null)
const busy = ref(false)
const error = ref('')
let active: AbortController | undefined
const initialValues = (fields: Field[]) => Object.fromEntries(fields.map(f=>[f.key,f.initial ?? '']))
function clearRequest() {
  active?.abort()
  active = undefined
  busy.value = false
  result.value = null
  error.value = ''
}
watch(operation, op=>{
  clearRequest()
  values.value = initialValues(op?.fields ?? [])
  rows.value = op?.rows ? [initialValues(op.rows.fields)] : []
},{immediate:true})
watch(productReadAccountEpoch, ()=>{
  clearRequest()
  values.value = initialValues(operation.value?.fields ?? [])
  rows.value = operation.value?.rows ? [initialValues(operation.value.rows.fields)] : []
})
onBeforeUnmount(clearRequest)
function addRow() {
  if(operation.value?.rows && rows.value.length<1000) rows.value.push(initialValues(operation.value.rows.fields))
}
function collect(fields:Field[], source:Record<string,string>) {
  const data:Record<string,unknown> = {}
  for(const f of fields) {
    const value=(source[f.key] ?? '').trim()
    if(!value && f.optional) continue
    if(!value) throw new Error(f.label+'不能为空')
    if(f.kind==='int') {
      if(!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value))) throw new Error(f.label+'需要非负整数')
      data[f.key]=Number(value)
    } else data[f.key]=value
  }
  return data
}
async function submit() {
  const op=operation.value
  if(!op || busy.value) return
  clearRequest()
  const controller=new AbortController()
  active=controller
  busy.value=true
  try {
    let body=collect(op.fields,values.value)
    if(op.rows) body[op.rows.key]=rows.value.map(row=>collect(op.rows!.fields,row))
    if(op.evidence) {
      const {as_of,...evidence}=body
      body={as_of,evidence}
    }
    const path='/api/mod/'+props.modId+'/'+op.key
    const options={signal:controller.signal,sideEffect:false,timeoutMs:15000}
    if(!op.get) await primeCsrfCookie(options)
    const response=op.get
      ? await api.get<{success:boolean;data:unknown;committed:boolean}>(path,body,options)
      : await api.post<{success:boolean;data:unknown;committed:boolean}>(path,body,options)
    if(active!==controller) return
    if(!response.success || response.committed!==false) throw new Error('未收到有效的只读计算回执')
    result.value=response.data
  } catch(e) {
    if(active===controller) error.value=e instanceof Error ? e.message : '业务请求失败'
  } finally {
    if(active===controller) { busy.value=false; active=undefined }
  }
}
const labels:Record<string,string>={handover_code:'交接单号',source_ref:'生产单号',revision:'交接版本',recorded_accepted:'原记录验收量',recorded_rejected:'原记录差异量',cost_evidence_ref:'人工登记成本凭证',planned_cost:'计划成本（元）',actual_cost:'人工登记实际成本（元）',cost_variance:'实际减计划（元）',cost_evidence_verified:'成本凭证已独立核验',financial_posted:'已财务过账',product_id:'产品 ID',warehouse_id:'仓库 ID',batch_no:'批次号',quantity:'数量',unit:'单位',sku:'SKU',style:'款式',color:'颜色',size:'尺码',missing_fields:'缺失资料字段',references_verified:'引用已核验',release_authorized:'已批准放行',ledger_id:'库存台账 ID',transaction_id:'库存流水 ID',expire_date:'有效期',formula_revision_id:'配方版本 ID',sds_document_id:'SDS 安全资料 ID',warehouse_review_id:'仓储审核 ID',ingredient_trace_id:'原料追溯 ID',quality_record_id:'质量记录 ID',release_review_id:'放行审核 ID',trace_record_id:'追溯记录 ID'}
const label=(key:string)=>labels[key]??key
const isRecord=(value:unknown):value is Record<string,unknown>=>typeof value==='object' && value!==null && !Array.isArray(value)
const sections=computed(()=>isRecord(result.value)?Object.entries(result.value):[['计算结果',result.value]] as [string,unknown][])
const tableRows=(value:unknown):Record<string,unknown>[]=>Array.isArray(value)?value.filter(isRecord):[]
const columns=(value:unknown)=>Array.from(new Set(tableRows(value).flatMap(row=>Object.keys(row))))
const display=(value:unknown):string=>value===null||value===undefined?'未记录':typeof value==='boolean'?(value?'是':'否'):Array.isArray(value)?value.map(display).join('、'):isRecord(value)?Object.entries(value).map(([k,v])=>label(k)+'：'+display(v)).join('；'):String(value)
</script>

<template>
  <section class="manufacturing-workbench">
    <h1>{{ title }}工作台</h1>
    <p role="note">仅提供业务计算与 ERP 原始证据查询，不写入订单、库存、工单或质量放行结果。资料完整不等于合规或审核通过。</p>
    <nav aria-label="行业业务操作">
      <button v-for="op in operations" :key="op.key" type="button" :aria-pressed="operation?.key===op.key" @click="selected=op.key">{{ op.title }}</button>
    </nav>
    <form v-if="operation" @submit.prevent="submit">
      <h2>{{ operation.title }}</h2>
      <div class="field-grid">
        <label v-for="f in operation.fields" :key="f.key">{{ f.label }}
          <input v-model="values[f.key]" :type="f.kind==='date'?'date':'text'" :inputmode="f.kind==='int'?'numeric':f.kind==='decimal'?'decimal':undefined" :required="!f.optional" />
        </label>
      </div>
      <fieldset v-if="operation.rows">
        <legend>业务明细</legend>
        <div v-for="(row,i) in rows" :key="i" class="field-grid">
          <label v-for="f in operation.rows.fields" :key="f.key">{{ f.label }}
            <input v-model="row[f.key]" :inputmode="f.kind==='int'?'numeric':f.kind==='decimal'?'decimal':undefined" :required="!f.optional" />
          </label>
          <button type="button" :disabled="rows.length===1" @click="rows.splice(i,1)">删除第 {{ i+1 }} 行</button>
        </div>
        <button type="button" :disabled="rows.length>=1000" @click="addRow">增加明细</button>
      </fieldset>
      <button type="submit" :disabled="busy">{{ busy?'正在查询或计算…':'执行'+operation.title }}</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <section v-if="result!==null" aria-live="polite">
      <h2>业务回执（未过账）</h2>
      <div v-for="[key,value] in sections" :key="key" class="result-section">
        <strong>{{ label(key) }}</strong>
        <div v-if="tableRows(value).length" class="table-scroll">
          <table><thead><tr><th v-for="col in columns(value)" :key="col">{{ label(col) }}</th></tr></thead>
            <tbody><tr v-for="(row,i) in tableRows(value)" :key="i"><td v-for="col in columns(value)" :key="col">{{ display(row[col]) }}</td></tr></tbody></table>
        </div>
        <p v-else>{{ Array.isArray(value)&&!value.length?'无记录':display(value) }}</p>
      </div>
    </section>
  </section>
</template>

<style scoped>
.manufacturing-workbench { padding: 20px; display: grid; gap: 16px; }
nav, .field-grid { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; }
label { display: grid; gap: 4px; }
input, button { padding: 8px 12px; color: inherit; background: transparent; border: 1px solid currentColor; border-radius: 6px; }
button[aria-pressed="true"] { font-weight: bold; outline: 2px solid currentColor; }
form, fieldset, .result-section { display: grid; gap: 12px; padding: 12px; }
.table-scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
td, th { padding: 6px; text-align: left; border-bottom: 1px solid currentColor; }
</style>
