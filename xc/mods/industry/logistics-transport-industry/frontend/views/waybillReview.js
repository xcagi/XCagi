function amount(s) {
  if(typeof s!=='string'||!/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(s)) throw Error('原凭证数量格式异常')
  const [w,f='']=s.split('.')
  return Number(w)*1000+Number(f.padEnd(3,'0'))
}

function format(n) {
  if(!Number.isSafeInteger(n)||n<0) throw Error('核对数量超出安全范围')
  return Math.floor(n/1000)+'.'+String(n%1000).padStart(3,'0')
}

export async function collectWaybill(read,source,signal) {
  if(typeof source!=='string'||!source.trim()||source.length>200||source!==source.trim()) throw Error('请输入完整托运单号')
  const matches=[]
  let after=''
  for(let i=0;i<100;i++){
    signal?.throwIfAborted()
    const page=await read(after?'?after='+encodeURIComponent(after):'')
    signal?.throwIfAborted()
    if(!Array.isArray(page.records)||page.records.length>50) throw Error('分页回执异常')
    let last=after
    for(const row of page.records){
      if(typeof row.code!=='string'||!/^[A-Za-z0-9_-]{1,64}$/.test(row.code)||row.code<=last) throw Error('交接分页顺序异常')
      last=row.code
      if(row.source_ref===source){
        matches.push(row)
        if(matches.length>50) throw Error('匹配超过50张交接单，未完成核对')
      }
    }
    if(page.next_after===null){
      const details=[]
      for(const row of matches){
        const detail=await read('/'+encodeURIComponent(row.code))
        signal?.throwIfAborted()
        for(const k of ['code','source_ref','subject','receiver','unit','expected','accepted','rejected','outstanding','revision','status','unresolved_receipts']){
          if(detail[k]!==row[k]) throw Error('交接记录已变化，请重新核对')
        }
        details.push(detail)
      }
      return details
    }
    if(!page.records.length||page.next_after!==last||last<=after) throw Error('分页游标异常')
    after=last
  }
  throw Error('交接清单超过100页，未完成全部读取')
}

export function reconcileWaybill(rows,source) {
  const groups=new Map(), evidence=new Set(), duplicates=new Set(), codes=new Set()
  let unresolved=0
  const remember=n=>{
    if(typeof n!=='string'||!n.trim()) throw Error('原凭证编号缺失')
    if(evidence.has(n)) duplicates.add(n)
    evidence.add(n)
  }
  for(const row of rows){
    if(row.source_ref!==source||codes.has(row.code)||!row.receiver||!row.subject||!['件','托'].includes(row.unit)||!Array.isArray(row.receipts)) throw Error('交接原件身份或单位异常')
    codes.add(row.code)
    let accepted=0,rejected=0,pending=0
    const rc=new Set()
    for(const r of row.receipts){
      if(!r.code||rc.has(r.code)) throw Error('回执身份重复')
      rc.add(r.code);remember(r.evidence)
      const a=amount(r.accepted),b=amount(r.rejected)
      if(!a&&!b||b&&!r.reason) throw Error('签收量或差异原因异常')
      accepted+=a;rejected+=b
      if(r.resolution){
        if(!b||!['replacement_received','return_confirmed','variance_agreed'].includes(r.resolution.outcome)||!r.resolution.note) throw Error('差异处置原件异常')
        remember(r.resolution.evidence)
      }else if(b) pending++
    }
    const expected=amount(row.expected),outstanding=amount(row.outstanding)
    if(!expected||accepted!==amount(row.accepted)||rejected!==amount(row.rejected)||expected!==accepted+rejected+outstanding||pending!==row.unresolved_receipts||row.revision!==row.receipts.length+1) throw Error('汇总与签收原件不一致')
    if(row.status!==(outstanding?(row.receipts.length?'partial':'open'):(rejected?'closed_with_discrepancy':'accepted'))) throw Error('交接状态异常')
    const key=JSON.stringify([row.receiver,row.subject,row.unit])
    const g=groups.get(key)||{receiver:row.receiver,subject:row.subject,unit:row.unit,expected:0,accepted:0,rejected:0,outstanding:0,pending:0}
    g.expected+=expected;g.accepted+=accepted;g.rejected+=rejected;g.outstanding+=outstanding;g.pending+=pending
    groups.set(key,g);unresolved+=pending
  }
  const totals=[...groups.values()].map(g=>({...g,expected:format(g.expected),accepted:format(g.accepted),rejected:format(g.rejected),outstanding:format(g.outstanding)}))
  return {state:!rows.length?'missing':duplicates.size?'exception':totals.some(g=>g.outstanding!=='0.000'||g.pending)?'pending':totals.some(g=>g.rejected!=='0.000')?'resolved_variance':'matched',duplicates:[...duplicates],unresolved,groups:duplicates.size?[]:totals}
}
