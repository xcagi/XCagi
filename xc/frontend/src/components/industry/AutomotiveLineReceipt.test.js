import {describe,it,expect} from 'vitest'
import {buildReceipt,validateDetail,receiptMatches} from '../../../../mods/industry/automotive-components-industry/frontend/views/lineReceipt.js'
const row={"code":"D1","subject":"P123 LOT-8","source_ref":"DEL1","receiver":"A1","unit":"件","expected":"5","accepted":"0","rejected":"0","outstanding":"5","revision":1,"receipts":[]}
const form={"code":"R1","evidence":"PROOF1","actual":"P123 LOT-8","total":"3","damaged":"1","note":"破损"}
const body=buildReceipt(row,form)
const done={...row,accepted:'2',rejected:'1',outstanding:'2',revision:2,receipts:[{...body,recorded_at:'2026-01-01'}]}
describe('automotive line-side label receipt',()=>{
 it('maps matching labels to good and damaged quantity and verifies original evidence',()=>{
  expect(body.accepted).toBe('2');expect(body.rejected).toBe('1')
  expect(receiptMatches(done,row,body)).toBe(true)
  expect(receiptMatches(row,row,body)).toBe(false)
  expect(receiptMatches({...done,receipts:[{...done.receipts[0],evidence:'OTHER'}]},row,body)).toBe(false)
 })
 it('rejects all physically arrived units on mismatched labels',()=>{
  expect(buildReceipt(row,{...form,actual:'WRONG',damaged:'0'})).toMatchObject({accepted:'0',rejected:'3'})
 })
 it.each([{total:'0'},{total:'6'},{total:'1.5'},{damaged:'4'},{actual:'WRONG'},{note:''},{actual:'a\nb'},{actual:'x'.repeat(161)},{code:'a b'},{evidence:''}])('rejects invalid form %j',change=>{
  expect(()=>buildReceipt(row,{...form,...change})).toThrow()
 })
 it('rejects duplicate receipts and contradictory persisted quantities; retains legacy records',()=>{
  expect(()=>buildReceipt(done,form)).toThrow()
  expect(()=>validateDetail({...done,accepted:'3'},'D1')).toThrow()
  expect(()=>validateDetail({...done,receipts:[{...done.receipts[0],reason:'LS1|["WRONG","bad"]'}]},'D1')).toThrow()
  expect(validateDetail({...done,receipts:[{...done.receipts[0],reason:'legacy'}]},'D1').revision).toBe(2)
 })
})
