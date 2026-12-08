import { describe, expect, it } from 'vitest'
import { collectPurchaseRows, reconcilePurchase } from '../../../../mods/industry/supply-chain-trade-industry/frontend/views/purchaseReview.js'

const input = {"source_ref":"PO-001","subject":"M-01/B1","unit":"件","expected":"10"}
const mk = (code,e,a,r,o,ev="V-"+code,resolution=null,unit="件")=>({code,source_ref:input.source_ref,subject:input.subject,receiver:"仓库",unit,expected:e,accepted:a,rejected:r,outstanding:o,revision:2,status:o!=="0"?"partial":r!=="0"?"closed_with_discrepancy":"accepted",unresolved_receipts:r!=="0"&&!resolution?1:0,receipts:[{code:"R",evidence:ev,accepted:a,rejected:r,reason:r!=="0"?"破损":"",recorded_at:"2026-12-08",resolution}]})
const a = mk('A','4','4','0','0'), b = mk('B','6','6','0','0'), d = mk('B','6','5','1','0')
const res = {"outcome":"return_confirmed","evidence":"D-B","note":"退回","recorded_at":"2026-12-08"}
describe('purchase order line reconciliation', () => {
  it('reconciles split arrivals and preserves missing, unregistered and excess quantities', () => {
    expect(reconcilePurchase([a,b],input).state).toBe('matched')
    expect(reconcilePurchase([a],input).unregistered).toBe('6.000')
    expect(reconcilePurchase([],input).state).toBe('missing')
    expect(reconcilePurchase([a,b],{...input,expected:'9'}).overregistered).toBe('1.000')
    expect(reconcilePurchase([a,mk('B','6','5','0','1')],input).outstanding).toBe('1.000')
  })
  it('keeps historic discrepancies and blocks duplicate evidence and mixed units', () => {
    expect(reconcilePurchase([a,d],input).state).toBe('pending')
    expect(reconcilePurchase([a,mk('B','6','5','1','0','V-B',res)],input).state).toBe('resolved_variance')
    expect(reconcilePurchase([a,{...b,receipts:[{...b.receipts[0],evidence:'V-A'}]}],input).state).toBe('exception')
    expect(reconcilePurchase([a,{...b,unit:'吨'}],input).unitMismatch).toBe(true)
    expect(reconcilePurchase([a,{...b,unit:'吨'}],input).accepted).toBe('4.000')
    expect(() => reconcilePurchase([a,{...b,accepted:'5'}],input)).toThrow()
    expect(() => reconcilePurchase([a,a],input)).toThrow()
  })
  it('reads all pages, rejects repeated cursors, changed records and transport errors', async () => {
    const read = async s => s===''?{records:[a],next_after:'A'}:s==='?after=A'?{records:[b],next_after:null}:s==='/A'?a:b
    expect(await collectPurchaseRows(read,input)).toHaveLength(2)
    await expect(collectPurchaseRows(async s=>s===''?{records:[a],next_after:'A'}:{records:[a],next_after:'A'},input)).rejects.toThrow()
    await expect(collectPurchaseRows(async s=>s===''?{records:[a],next_after:null}:{...a,revision:3},input)).rejects.toThrow()
    await expect(collectPurchaseRows(async()=>{throw Error('503')},input)).rejects.toThrow()
    expect(await collectPurchaseRows(async()=>({records:[],next_after:null}),input)).toHaveLength(0)
  })
})
