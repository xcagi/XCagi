function count(v) { if(typeof v!=='string'||!/^(0|[1-9][0-9]{0,9})$/.test(v)) throw Error('数量须为非负整数'); return Number(v) }

function id(v){return typeof v==='string'&&/^[A-Za-z0-9_-]{1,64}$/.test(v)}

function label(v,max){if(typeof v!=='string'||v!==v.trim()||!v||v.length>max||/[\u0000-\u001f\u007f]/.test(v)) throw Error('标签或凭证无效');return v}

function validateDetail(row,code){
 if(!row||!id(code)||row.code!==code||!['件','箱'].includes(row.unit)||!Array.isArray(row.receipts)||row.revision!==row.receipts.length+1||!Number.isSafeInteger(row.revision)) throw Error('原交接单身份或版本无效')
 label(row.subject,200);label(row.source_ref,200);label(row.receiver,200)
 const expected=count(row.expected), good=count(row.accepted), bad=count(row.rejected), remaining=count(row.outstanding)
 if(!expected||expected!==good+bad+remaining) throw Error('交接数量不平衡')
 let a=0,b=0;const codes=new Set(),proofs=new Set()
 for(const e of row.receipts){
  if(!e||!id(e.code)||codes.has(e.code)||proofs.has(e.evidence)||typeof e.reason!=='string'||typeof e.recorded_at!=='string'||!e.recorded_at) throw Error('原凭证无效或重复')
  label(e.evidence,200);codes.add(e.code);proofs.add(e.evidence)
  const g=count(e.accepted),d=count(e.rejected)
  if(!g&&!d||d&&!e.reason.trim()) throw Error('原凭证数量或原因无效')
  a+=g;b+=d;if(a>good||b>bad)throw Error('原凭证数量不一致')
  if(e.reason.startsWith('LS1|')) verifyTag(row,e.reason,g,d)
 }
 if(a!==good||b!==bad)throw Error('原凭证数量不一致')
 return row
}

function verifyTag(row,reason,good,bad){
 let parts;try{parts=JSON.parse(reason.slice(4))}catch{throw Error('标签回执格式无效')}
 if(!Array.isArray(parts)||parts.length!==2||reason.length>300)throw Error('标签回执格式无效')
 const actual=label(parts[0],160),note=parts[1]
 if(typeof note!=='string'||note.length>80||note!==note.trim()||/[\u0000-\u001f\u007f]/.test(note)||bad&&!note||actual!==row.subject&&good)throw Error('标签不符不得记合格，差异须有原因')
 return {actual,note,matched:actual===row.subject}
}

function buildReceipt(row,form){
 validateDetail(row,row?.code)
 if(!id(form.code))throw Error('回执编号无效')
 const evidence=label(form.evidence,200), actual=label(form.actual,160), total=count(form.total), damaged=count(form.damaged), note=form.note
 if(!total||total>count(row.outstanding)||damaged>total||actual!==row.subject&&damaged!==0)throw Error('实到数量或破损数量无效')
 if(row.receipts.some(e=>e.code===form.code||e.evidence===evidence))throw Error('原编号或凭证已使用')
 const good=actual===row.subject?total-damaged:0,bad=total-good
 const reason='LS1|'+JSON.stringify([actual,note])
 verifyTag(row,reason,good,bad)
 return {code:form.code,evidence,accepted:String(good),rejected:String(bad),reason,revision:row.revision}
}

function receiptMatches(detail,prior,body){
 try{validateDetail(detail,prior.code)}catch{return false}
 if(!['subject','source_ref','receiver','unit','expected'].every(k=>detail[k]===prior[k])||detail.revision<=prior.revision)return false
 return detail.receipts.some(e=>['code','evidence','accepted','rejected','reason'].every(k=>e[k]===body[k]))
}

export { validateDetail, verifyTag, buildReceipt, receiptMatches }
