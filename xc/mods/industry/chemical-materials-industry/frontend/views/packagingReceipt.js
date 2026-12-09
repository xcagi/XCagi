function codeOk(x){return typeof x==='string'&&/^[A-Za-z0-9_-]{1,64}$/.test(x)}

function quantity(x,unit){if(!['桶','千克'].includes(unit)||typeof x!=='string'||!/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(x))throw Error('数量格式无效');const [a,f='']=x.split('.');const n=Number(a)*1000+Number(f.padEnd(3,'0'));if(unit==='桶'&&n%1000)throw Error('桶数必须为整数');return n}

function display(n){const a=Math.floor(n/1000), f=String(n%1000).padStart(3,'0').replace(/0+$/,'');return f?a+'.'+f:String(a)}

function field(x,max,required=true){if(typeof x!=='string'||x!==x.trim()||/[\u0000-\u001f\u007f]/.test(x)||x.length>max||(required&&!x))throw Error('编号或标签无效');return x}

function validateDetail(row,code){if(!row||!codeOk(code)||row.code!==code||!Array.isArray(row.receipts)||row.revision!==row.receipts.length+1)throw Error('原单身份或版本无效');for(const k of ['subject','source_ref','receiver'])field(row[k],200);const q=x=>quantity(x,row.unit);const expected=q(row.expected), accepted=q(row.accepted), rejected=q(row.rejected), outstanding=q(row.outstanding);if(!expected||expected!==accepted+rejected+outstanding)throw Error('原单数量不平');let a=0,b=0;const ids=new Set(),proofs=new Set();for(const e of row.receipts){if(!e||!codeOk(e.code)||ids.has(e.code)||proofs.has(e.evidence)||typeof e.reason!=='string'||typeof e.recorded_at!=='string'||!e.recorded_at)throw Error('原回执无效');field(e.evidence,200);ids.add(e.code);proofs.add(e.evidence);const good=q(e.accepted),bad=q(e.rejected);if(!good&&!bad||bad&&!e.reason.trim())throw Error('原回执数量无效');a+=good;b+=bad;if(a>accepted||b>rejected)throw Error('原回执汇总不符')}if(a!==accepted||b!==rejected)throw Error('原回执汇总不符');return row}

function buildReceipt(row,form){validateDetail(row,row?.code);if(!codeOk(form.code))throw Error('回执编号无效');const evidence=field(form.evidence,200),label=field(form.label,200),sds=field(form.sds,80,false);if(row.receipts.some(e=>e.code===form.code||e.evidence===evidence))throw Error('原编号或凭证已使用');const total=quantity(form.total,row.unit),damage=quantity(form.damage,row.unit);if(!total||damage>total||total>quantity(row.outstanding,row.unit))throw Error('本次点收数量超限');const mismatch=label!==row.subject;const bad=mismatch||!sds?total:damage;const reason='CP1|'+JSON.stringify({label,sds,damage:display(damage),mismatch});if(reason.length>300)throw Error('标签及资料引用超出原回执容量，请使用可追溯短编号');return {code:form.code,evidence,accepted:display(total-bad),rejected:display(bad),reason,revision:row.revision}}

function receiptMatches(detail,prior,body){try{validateDetail(detail,prior.code);if(!['subject','source_ref','receiver','unit','expected'].every(k=>detail[k]===prior[k])||detail.revision<=prior.revision)return false;const e=detail.receipts.find(x=>x.code===body.code);return !!e&&e.evidence===body.evidence&&e.reason===body.reason&&quantity(e.accepted,detail.unit)===quantity(body.accepted,detail.unit)&&quantity(e.rejected,detail.unit)===quantity(body.rejected,detail.unit)}catch{return false}}

function recovery(detail,prior,body){validateDetail(detail,prior.code);if(receiptMatches(detail,prior,body))return 'confirmed';if(!['subject','source_ref','receiver','unit','expected'].every(k=>detail[k]===prior[k])||detail.revision!==prior.revision||detail.receipts.some(e=>e.code===body.code||e.evidence===body.evidence))return 'conflict';return 'retry'}

export { quantity, validateDetail, buildReceipt, receiptMatches, recovery }
