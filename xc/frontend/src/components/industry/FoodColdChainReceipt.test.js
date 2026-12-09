import { describe, it, expect } from 'vitest'
import { quantity, date, buildReceipt, validateDetail, receiptMatches, recovery } from '../../../../mods/industry/food-beverage-industry/frontend/views/coldChainReceipt.js'
const row={"code":"D1","subject":"FOOD/B1","source_ref":"T1","receiver":"COLD1","expected":"5.125","accepted":"0","rejected":"0","outstanding":"5.125","revision":1,"unit":"千克","receipts":[]}
const form={"code":"R1","evidence":"ARR1","label":"FOOD/B1","arrival":"2026-12-09","expiry":"2026-12-10","spec":"SPEC-1","min":"-2.5","max":"4","actual":"4.00","total":"2.125","damage":"0.125"}
const body=buildReceipt(row,form)
const done={...row,accepted:'2',rejected:'0.125',outstanding:'3',revision:2,receipts:[{...body,recorded_at:'2026-12-09'}]}
describe('food cold chain receipt',()=>{
  it('balances quantities with inclusive temperature bounds',()=>{
    expect(body.accepted).toBe('2'); expect(body.rejected).toBe('0.125'); expect(buildReceipt(row,{...form,actual:'-2.5'}).accepted).toBe('2')
  })
  it.each([{label:'FOOD/B2'},{expiry:''},{expiry:'2026-12-09'},{expiry:'2026-12-08'},{spec:''},{min:''},{max:''},{actual:''},{actual:'4.01'},{actual:'-2.51'}])('holds all measured quantity for a discrepancy %j',changes=>{
    expect(buildReceipt(row,{...form,...changes}).accepted).toBe('0'); expect(buildReceipt(row,{...form,...changes}).rejected).toBe('2.125')
  })
  it.each([{arrival:'2026-02-29'},{expiry:'2026-04-31'},{arrival:''},{min:'4.01'},{actual:'1e0'},{actual:'101'},{total:'0'},{total:'5.126'},{damage:'3'},{code:'bad code'},{evidence:''}])('rejects invalid input %j',changes=>expect(()=>buildReceipt(row,{...form,...changes})).toThrow())
  it('preserves exact units and valid leap days',()=>{
    expect(date('2028-02-29')).toBe('2028-02-29'); expect(quantity('2.000','箱')).toBe(2000); expect(()=>quantity('1.1','箱')).toThrow()
  })
  it('retries only original request and confirms exact persisted receipt',()=>{
    expect(recovery(row,row,body)).toBe('retry'); expect(recovery(done,row,body)).toBe('confirmed'); expect(recovery({...done,receipts:[{...done.receipts[0],reason:'other'}]},row,body)).toBe('conflict'); expect(receiptMatches({...done,subject:'other'},row,body)).toBe(false); expect(()=>validateDetail({...done,accepted:'1',outstanding:'4'},'D1')).toThrow(); expect(()=>buildReceipt(done,form)).toThrow()
  })
})
