function count(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})$/.test(value)) throw new Error('交检数量须为非负整数')
  return Number(value)
}

function codeValid(value) { return typeof value === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(value) }

function validateDetail(row, code) {
  if (!row || !codeValid(code) || row.code !== code || !['件','套'].includes(row.unit) ||
    !Number.isSafeInteger(row.revision) || row.revision < 1 || !Array.isArray(row.receipts) ||
    row.revision !== row.receipts.length + 1 || !['subject','source_ref','receiver'].every(k => typeof row[k] === 'string' && row[k].trim())) throw new Error('原交接单身份或版本无效')
  const expected=count(row.expected), accepted=count(row.accepted), rejected=count(row.rejected), remaining=count(row.outstanding)
  if (!expected || expected !== accepted+rejected+remaining) throw new Error('交接数量不平衡')
  const ids=new Set(), proofs=new Set()
  let a=0,b=0
  for (const e of row.receipts) {
    if (!e || !codeValid(e.code) || typeof e.evidence !== 'string' || !e.evidence.trim() || ids.has(e.code) || proofs.has(e.evidence) || typeof e.reason !== 'string' || typeof e.recorded_at !== 'string' || !e.recorded_at) throw new Error('原凭证无效或重复')
    ids.add(e.code); proofs.add(e.evidence)
    const good=count(e.accepted), bad=count(e.rejected)
    if ((!good&&!bad)||(bad&&!e.reason.trim())) throw new Error('原凭证数量或说明无效')
    a+=good; b+=bad
    if(a>accepted||b>rejected) throw new Error('原凭证与汇总不一致')
  }
  if(a!==accepted||b!==rejected) throw new Error('原凭证与汇总不一致')
  return row
}

function dimension(value) {
  if (typeof value !== 'string' || !/^-?(0|[1-9][0-9]{0,5})(\.[0-9]{1,3})?$/.test(value)) throw new Error('尺寸须为毫米值，最多三位小数')
  const negative=value.startsWith('-')
  const [whole,fraction='']=value.replace(/^-/,'').split('.')
  const result=Number(whole)*1000+Number(fraction.padEnd(3,'0'))
  return result===0?0:negative?-result:result
}

function identifier(value) {
  if(typeof value!=='string'||!value.trim()||value.trim().length>40||/[;=\r\n]/.test(value)) throw new Error('图纸版本及尺寸特性须为1至40字，不含分隔符')
  return value.trim()
}

function buildReceipt(row, form) {
  validateDetail(row,row?.code)
  if(!codeValid(form.code)) throw new Error('回执编号无效')
  const evidence=typeof form.evidence==='string'?form.evidence.trim():''
  if(!evidence||evidence.length>200) throw new Error('须提供原检验交接单号')
  if(row.receipts.some(e=>e.code===form.code||e.evidence===evidence)) throw new Error('该编号或凭证已登记')
  const drawing=identifier(form.drawing), characteristic=identifier(form.characteristic)
  const lower=dimension(form.lower),upper=dimension(form.upper)
  if(lower>upper) throw new Error('尺寸下限不得大于上限')
  if(typeof form.measured!=='string'||form.measured.length>80) throw new Error('实测值无效')
  const raw=form.measured.split(',').map(v=>v.trim())
  if(raw.length>5||raw.length>count(row.outstanding)) throw new Error('每次须实测1至5件/套且不超过待确认量')
  const measured=raw.map(dimension)
  const accepted=measured.filter(v=>v>=lower&&v<=upper).length,rejected=measured.length-accepted
  const note=typeof form.note==='string'?form.note.trim():''
  if(note.length>50||/[;=\r\n]/.test(note)||(rejected&&!note)) throw new Error('超差须填写说明（最多50字，不含分隔符）')
  const reason='单特性(mm);图纸='+drawing+';特性='+characteristic+';下限='+form.lower+';上限='+form.upper+';实测='+raw.join(',')+';说明='+note
  if(reason.length>300) throw new Error('记录超过原回执长度限制')
  return {code:form.code,evidence,accepted:String(accepted),rejected:String(rejected),reason,revision:row.revision}
}

function receiptMatches(detail, prior, body) {
  try {validateDetail(detail,prior.code)} catch {return false}
  if(!['subject','source_ref','receiver','unit','expected'].every(k=>detail[k]===prior[k])||detail.revision<=prior.revision) return false
  const entry=detail.receipts.find(e=>e.code===body.code)
  return !!entry&&['code','evidence','accepted','rejected','reason'].every(k=>entry[k]===body[k])
}

export { validateDetail, dimension, buildReceipt, receiptMatches }
