import { describe, it, expect } from 'vitest'
import { quantity, validateDetail, buildReceipt, receiptMatches, recovery } from '../../../../mods/industry/chemical-materials-industry/frontend/views/packagingReceipt.js'
const row={code:'D1',subject:'P1/B1',source_ref:'W1',receiver:'A1',expected:'5.125',accepted:'0',rejected:'0',outstanding:'5.125',revision:1,unit:'千克',receipts:[]}
const form={code:'R1',evidence:'PROOF1',label:'P1/B1',sds:'SDS-1',total:'2.125',damage:'0.125'}
const body=buildReceipt(row,form)
const done={...row,accepted:'2',rejected:'0.125',outstanding:'3',revision:2,receipts:[{...body,recorded_at:'2026-12-09'}]}
describe('chemical packaging batch receipt',()=>{
  it('balances exact quantities and verifies persisted original evidence',()=>{
    expect(body.accepted).toBe('2')
    expect(body.rejected).toBe('0.125')
    expect(receiptMatches(done,row,body)).toBe(true)
    expect(JSON.parse(body.reason.slice(4))).toEqual({label:'P1/B1',sds:'SDS-1',damage:'0.125',mismatch:false})
  })
  it('counts a different label or missing SDS reference as discrepancy without double counting damage',()=>{
    expect(buildReceipt(row,{...form,label:'P1/B2'}).rejected).toBe('2.125')
    expect(buildReceipt(row,{...form,sds:''}).accepted).toBe('0')
    expect(buildReceipt(row,{...form,sds:'',damage:'2.125'}).rejected).toBe('2.125')
  })
  it.each(['0','-1','1e1','0.0001','5.126','01','NaN'])('rejects invalid total %s',total=>{
    expect(()=>buildReceipt(row,{...form,total})).toThrow()
  })
  it('checks bucket count and three-decimal kilogram precision',()=>{
    expect(()=>quantity('1.1','桶')).toThrow()
    expect(quantity('2.000','桶')).toBe(2000)
    expect(quantity('9999999999.999','千克')).toBe(9999999999999)
    expect(()=>buildReceipt(row,{...form,damage:'3'})).toThrow()
  })
  it('rejects invalid identifiers, overflow and duplicate original evidence',()=>{
    expect(()=>buildReceipt(row,{...form,code:'x y'})).toThrow()
    expect(()=>buildReceipt(row,{...form,evidence:''})).toThrow()
    expect(()=>buildReceipt(row,{...form,label:'x'.repeat(200),sds:'y'.repeat(80)})).toThrow()
    expect(()=>buildReceipt(done,form)).toThrow()
  })
  it('never confirms a missing, altered or unbalanced original receipt',()=>{
    expect(recovery(row,row,body)).toBe('retry')
    expect(recovery(done,row,body)).toBe('confirmed')
    expect(recovery({...done,receipts:[{...done.receipts[0],reason:'other'}]},row,body)).toBe('conflict')
    expect(receiptMatches({...done,subject:'other'},row,body)).toBe(false)
    expect(()=>validateDetail({...done,accepted:'1',outstanding:'4'},'D1')).toThrow()
  })
})
