import { describe, expect, it } from 'vitest'
import { advisorProfileFromContext } from './contactIntakeBridge'

describe('immediate customer profile facts', () => {
  it('copies all three first-step facts before any model response', () => {
    expect(advisorProfileFromContext('我是贸易公司老板，我们主要做电子配件批发，我平时主要忙出货单 Excel、核对库存和月底考勤。')).toEqual({
      userRole: '企业负责人',
      industry: '我们主要做电子配件批发',
      roleSummary: '我平时主要忙出货单 Excel、核对库存和月底考勤',
    })
  })

  it('retains explicit facts from independent customer turns and the full work list', () => {
    expect(advisorProfileFromContext('我是老板\n\n我们公司做电子配件批发\n\n我每天处理出货单 Excel，核对库存，月底整理考勤')).toEqual({
      userRole: '企业负责人', industry: '我们公司做电子配件批发',
      roleSummary: '我每天处理出货单 Excel，核对库存，月底整理考勤',
    })
  })

  it('recognizes explicit field labels and later factual corrections', () => {
    expect(advisorProfileFromContext('身份：老板\n公司做什么：电子配件批发\n日常工作：核对库存与出货单\n\n岗位角色：财务')).toEqual({
      userRole: '财务', industry: '电子配件批发', roleSummary: '核对库存与出货单',
    })
  })

  it('recognizes a company owner and a directly stated small company business', () => {
    expect(advisorProfileFromContext('我是贸易公司的负责人，我们是一家做五金批发的小公司，我每天整理订单')).toEqual({
      userRole: '企业负责人', industry: '我们是一家做五金批发的小公司', roleSummary: '我每天整理订单',
    })
    expect(advisorProfileFromContext('我们公司业务：食品制造')).toEqual({ industry: '食品制造' })
    expect(advisorProfileFromContext('我负责对账')).toEqual({ roleSummary: '我负责对账' })
  })

  it('combines additional work facts across sentences and turns without duplicates', () => {
    const first = '我每天处理出货单 Excel'
    const second = '月底还要整理考勤'
    expect(advisorProfileFromContext(`${first}。${second}。`)).toEqual({ roleSummary: `${first}，${second}` })
    expect(advisorProfileFromContext(`${first}\n\n${second}\n\n${first}`)).toEqual({ roleSummary: `${first}，${second}` })
  })

  it.each([
    ['合伙人', '企业负责人'], ['跟单员', '业务或销售'], ['行政', '运营或行政'],
    ['会计', '财务'], ['程序员', 'IT或技术'], ['其他岗位', '其他'],
    ['业务或销售', '业务或销售'], ['运营或行政', '运营或行政'], ['IT或技术', 'IT或技术'],
    ['企业负责人', '企业负责人'], ['公司老板', '企业负责人'],
  ])('maps the explicit role %s to the existing radio value', (source, value) => {
    expect(advisorProfileFromContext('我是' + source)).toEqual({ userRole: value })
  })

  it.each([
    '我是老板吗？', '我的老板是财务', '我的客户是老板，每天整理出货单',
    '假如我是老板，我们做电子配件批发，我每天核对库存',
    '比如，我是老板，我每天核对库存',
    '请写一段客户自述：我是老板，我们做批发，我每天核对库存',
    '请生成示例\n我是老板',
    '他告诉我：“我是老板，我每天核对库存”',
    '你好，我现在就想买 ¥99 体验版或 ¥3,000 买断',
    '我是 constructor',
  ])('does not invent a customer profile from %s', (context) => {
    expect(advisorProfileFromContext(context)).toEqual({})
  })

  it('does not infer industry or role from business needs', () => {
    expect(advisorProfileFromContext('我想整理出货单 Excel、核对库存和月底考勤')).toEqual({
      roleSummary: '我想整理出货单 Excel、核对库存和月底考勤',
    })
    expect(advisorProfileFromContext('公司业务：电子配件批发')).toEqual({ industry: '电子配件批发' })
  })

  it('removes an explicitly retracted role but keeps a different known role', () => {
    expect(advisorProfileFromContext('我是老板\n我不是公司老板')).toEqual({ userRole: '' })
    expect(advisorProfileFromContext('我不是老板')).toEqual({ userRole: '' })
    expect(advisorProfileFromContext('我是财务\n我不是老板')).toEqual({ userRole: '财务' })
    expect(advisorProfileFromContext('我是老板\n\n刚才说错了，我不是企业负责人，我的岗位暂未说明')).toEqual({ userRole: '' })
  })

  it('returns explicit clearing instructions for unknown fields, including after previous facts', () => {
    const cleared = { userRole: '', industry: '', roleSummary: '' }
    const unknown = '身份：未知\n公司业务：不确定\n日常工作：待补充'
    expect(advisorProfileFromContext(unknown)).toEqual(cleared)
    expect(advisorProfileFromContext('我是老板，我们做五金批发，我每天核对库存。\n\n' + unknown)).toEqual(cleared)
  })

  it('keeps independent company and work facts when retracting a role', () => {
    expect(advisorProfileFromContext('我们做老板电器批发。日常工作：整理老板审批的报表。我不是老板。')).toEqual({
      industry: '我们做老板电器批发', roleSummary: '整理老板审批的报表', userRole: '',
    })
  })

  it('replaces explicit corrections and clears withdrawn business or work facts', () => {
    expect(advisorProfileFromContext('我们公司主要做五金批发。不是五金批发，是做食品生产的。')).toEqual({ industry: '是做食品生产的' })
    expect(advisorProfileFromContext('我们公司主要做五金批发。不是五金批发。')).toEqual({ industry: '' })
    expect(advisorProfileFromContext('我们公司主要做五金批发。我们公司不再做五金批发。')).toEqual({ industry: '' })
    expect(advisorProfileFromContext('我每天核对库存。不是核对库存，是整理考勤。')).toEqual({ roleSummary: '是整理考勤' })
    expect(advisorProfileFromContext('我每天核对库存。我不再核对库存。')).toEqual({ roleSummary: '' })
  })

  it.each<[string, ReturnType<typeof advisorProfileFromContext>]>([
    ["我每天核对库存，整理订单。\n\n我不再核对库存。", {"roleSummary":"整理订单"}],
    ["我每天核对库存，整理订单。\n\n我不再核对库存，是整理考勤。", {"roleSummary":"整理订单，是整理考勤"}],
    ["我每天核对库存，整理订单。\n\n我不再处理采购。", {"roleSummary":"我每天核对库存，整理订单"}],
    ["我每天核对库存和整理订单。\n\n我不再核对库存。", {}],
    ["我每天核对库存和整理订单。\n\n我不再核对库存。\n\n日常工作：待补充", {"roleSummary":""}],
    ["我每天核对库存，整理订单。\n\n我每天不再核对库存。", {"roleSummary":"整理订单"}],
    ["我每天核对库存，整理库存。\n\n我不再核对库存。", {"roleSummary":"整理库存"}],
    ["我不再核对库存。", {}],
    ["我不再核对库存。\n\n我每天整理订单。", {"roleSummary":"我每天整理订单"}],
    ["我不再处理采购。\n\n日常工作：整理考勤", {"roleSummary":"整理考勤"}],
    ["我每天核对库存，整理订单。\n\n不是核对库存，是整理考勤。", {"roleSummary":"整理订单，是整理考勤"}],
    ["我们每天核对库存，整理订单。\n\n我们不再核对库存。", {"roleSummary":"整理订单"}],
  ])('preserves independent work facts or defers ambiguous retractions: %s', (context, expected) => {
    expect(advisorProfileFromContext(context)).toEqual(expected)
  })

  it('bounds raw context and the two text fields without splitting emoji', () => {
    expect(advisorProfileFromContext('我是老板\n' + '字'.repeat(24000))).toEqual({})
    const profile = advisorProfileFromContext('公司业务：' + '电'.repeat(127) + '🔧配件\n日常工作：' + '单'.repeat(1999) + '📋录入')
    expect(Array.from(profile.industry!)).toHaveLength(128)
    expect(profile.industry).toMatch(/🔧$/u)
    expect(Array.from(profile.roleSummary!)).toHaveLength(2000)
    expect(profile.roleSummary).toMatch(/📋$/u)
  })
})
