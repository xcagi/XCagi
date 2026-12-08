import { it, expect } from 'vitest'
import { collectWaybill, reconcileWaybill } from '../../../../mods/industry/logistics-transport-industry/frontend/views/waybillReview.js'

const source = 'WB-01'
function mk(code,receiver,unit='件',subject='货物A',evidence='POD-'+code){return {code,source_ref:source,receiver,subject,unit,expected:'2.125',accepted:'2.125',rejected:'0',outstanding:'0',revision:2,status:'accepted',unresolved_receipts:0,receipts:[{code:'R',evidence,accepted:'2.125',rejected:'0',reason:'',resolution:null}]}}
it("精确加总", async () => { expect(await (()=>reconcileWaybill([mk('A','东站'),mk('B','东站')],source).groups[0].accepted==='4.250')()).toBe(true) })
it("站点隔离", async () => { expect(await (()=>reconcileWaybill([mk('A','东站'),mk('B','西站')],source).groups.length===2)()).toBe(true) })
it("单位隔离", async () => { expect(await (()=>reconcileWaybill([mk('A','东站'),mk('B','东站','托')],source).groups.length===2)()).toBe(true) })
it("货物隔离", async () => { expect(await (()=>reconcileWaybill([mk('A','东站'),mk('B','东站','件','货物B')],source).groups.length===2)()).toBe(true) })
it("重复凭证不汇总", async () => { expect(await (()=>{const x=reconcileWaybill([mk('A','东站'),mk('B','西站','件','货物A','POD-A')],source);return x.state==='exception'&&x.groups.length===0&&x.duplicates[0]==='POD-A'})()).toBe(true) })
it("空记录", async () => { expect(await (()=>reconcileWaybill([],source).state==='missing')()).toBe(true) })
it("待确认", async () => { expect(await (()=>{const x=mk('A','东站');x.expected='3';x.outstanding='0.875';x.status='partial';return reconcileWaybill([x],source).state==='pending'})()).toBe(true) })
it("差异处置", async () => { expect(await (()=>{const x=mk('A','东站');x.accepted='2';x.rejected='0.125';x.status='closed_with_discrepancy';x.unresolved_receipts=1;Object.assign(x.receipts[0],{accepted:'2',rejected:'0.125',reason:'破损'});if(reconcileWaybill([x],source).state!=='pending')return false;x.unresolved_receipts=0;x.receipts[0].resolution={outcome:'return_confirmed',evidence:'RETURN-A',note:'已退回'};return reconcileWaybill([x],source).state==='resolved_variance'})()).toBe(true) })
it("汇总不符", async () => { expect(await (()=>{try{reconcileWaybill([{...mk('A','东站'),accepted:'1'}],source);return false}catch{return true}})()).toBe(true) })
it("多页精确匹配", async () => { expect(await (async()=>{const a=mk('A','东站'),b=mk('B','西站'),c={...mk('C','东站'),source_ref:'WB-010'};const x=await collectWaybill(async s=>s===''?{records:[a],next_after:'A'}:s==='?after=A'?{records:[b,c],next_after:null}:s==='/A'?a:b,source);return x.length===2&&x[1].code==='B'})()).toBe(true) })
it("循环游标", async () => { expect(await (async()=>{const a=mk('A','东站');try{await collectWaybill(async()=>({records:[a],next_after:'A'}),source);return false}catch{return true}})()).toBe(true) })
it("版本变化", async () => { expect(await (async()=>{const a=mk('A','东站');try{await collectWaybill(async s=>s===''?{records:[a],next_after:null}:{...a,revision:3},source);return false}catch{return true}})()).toBe(true) })
it("读取失败", async () => { expect(await (async()=>{try{await collectWaybill(async()=>{throw Error('403')},source);return false}catch{return true}})()).toBe(true) })
it("取消请求", async () => { expect(await (async()=>{try{await collectWaybill(async()=>({records:[],next_after:null}),source,{throwIfAborted(){throw Error('aborted')}});return false}catch{return true}})()).toBe(true) })
