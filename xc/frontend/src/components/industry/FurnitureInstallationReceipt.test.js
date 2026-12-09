import { describe, expect, it } from 'vitest'
import { buildReceipt, validateDetail, recovery } from '../../../../mods/industry/home-furniture-industry/frontend/views/installationReceipt.js'
const row={code:'D1',subject:'ROOM1 / CABINET-A',source_ref:'OUT1',receiver:'班组1',unit:'套',expected:'10',accepted:'0',rejected:'0',outstanding:'10',revision:1,receipts:[]}
const form={code:'R1',evidence:'P1',label:row.subject,total:'6',damage:'1',incomplete:'2'}
describe('furniture installation receipt',()=>{
  it('balances integer classifications',()=>expect(buildReceipt(row,form)).toMatchObject({accepted:'3',rejected:'3'}))
  it('rejects a mismatched complete label',()=>expect(buildReceipt(row,{...form,label:'WRONG',damage:'0',incomplete:'0'})).toMatchObject({accepted:'0',rejected:'6'}))
  it.each([{total:'0'},{total:'11'},{total:'1.5'},{damage:'-1'},{incomplete:'6'},{label:'WRONG'},{label:''},{code:'bad code'},{code:undefined},{code:null},{evidence:''}])('rejects invalid form %j',x=>expect(()=>buildReceipt(row,{...form,...x})).toThrow())
  it.each([{unit:'kg'},{expected:'11'},{revision:2}])('rejects invalid original %j',x=>expect(()=>validateDetail({...row,...x},row.code)).toThrow())
  it('reconciles exact receipt, conflict and retry',()=>{
    const body=buildReceipt(row,form)
    const saved={...row,accepted:'3',rejected:'3',outstanding:'4',revision:2,receipts:[body]}
    expect(recovery(saved,row,body)).toBe('confirmed')
    expect(recovery(row,row,body)).toBe('retry')
    expect(recovery({...saved,receipts:[{...body,reason:'other'}]},row,body)).toBe('conflict')
    expect(recovery({...row,receiver:'OTHER'},row,body)).toBe('conflict')
    expect(()=>buildReceipt(saved,{...form,total:'4'})).toThrow()
  })
})
