import { describe, expect, it } from 'vitest'
import { buildReceipt, validateDetail, receiptMatches, recovery, verifyTag } from '../../../../mods/industry/textile-apparel-industry/frontend/views/cutReceipt.js'
const row={"code":"D1","subject":"STYLE-A / BLUE / M / LOT7","source_ref":"OUT1","receiver":"班组1","unit":"件","expected":"10","accepted":"0","rejected":"0","outstanding":"10","revision":1,"receipts":[]}
const form={"code":"R1","evidence":"PROOF1","label":"STYLE-A / BLUE / M / LOT7","total":"6","damage":"1","stain":"1","cut":"1"}
describe('textile cut receipt', () => {
  it('balances classification, including entirely defective matching labels', () => {
    expect(buildReceipt(row,form)).toMatchObject({accepted:'3',rejected:'3'})
    expect(buildReceipt(row,{...form,stain:'4'}).accepted).toBe('0')
    expect(buildReceipt(row,{...form,label:'WRONG',damage:'0',stain:'0',cut:'0'})).toMatchObject({accepted:'0',rejected:'6'})
    expect(buildReceipt({...row,unit:'包'},form).accepted).toBe('3')
  })
  it.each([{"total":"0"},{"total":"11"},{"total":"1.1"},{"damage":"-1"},{"stain":"5"},{"cut":"5"},{"label":"WRONG"},{"label":""},{"code":"bad code"},{"evidence":""},{"label":"a\nb"}])('rejects invalid form %j', x => expect(()=>buildReceipt(row,{...form,...x})).toThrow())
  it.each([{"unit":"kg"},{"expected":"11"},{"revision":2},{"accepted":"1","outstanding":"9"}])('rejects invalid row %j', x => expect(()=>validateDetail({...row,...x},row.code)).toThrow())
  it('reconciles only original evidence', () => {
    const body=buildReceipt(row,form)
    const saved={...row,accepted:'3',rejected:'3',outstanding:'4',revision:2,receipts:[{...body,recorded_at:'2026-12-09'}]}
    expect(receiptMatches(saved,row,body)).toBe(true)
    expect(recovery(saved,row,body)).toBe('confirmed')
    expect(recovery(row,row,body)).toBe('retry')
    expect(recovery({...row,receiver:'OTHER'},row,body)).toBe('conflict')
    expect(()=>buildReceipt(saved,{...form,total:'4'})).toThrow()
    expect(()=>verifyTag(row,'TX1|["WRONG",0,0,0]',1,0)).toThrow()
  })
})
