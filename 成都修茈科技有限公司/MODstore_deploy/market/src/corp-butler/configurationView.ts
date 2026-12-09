/** Split only the official configuration appendix. Keep historical replies readable. */
export function configurationView(markdown: string): { summary: string; details: string } {
  const marker = '\n### 配置明细\n'
  const content = markdown.replace(/\r\n/g, '\n')
  const position = content.indexOf(marker)
  if (position >= 0) {
    return { summary: content.slice(0, position), details: content.slice(position + marker.length) }
  }

  // Earlier replies had one placeholder per empty group and all uncovered terms in one bullet.
  const legacy = content.replace(
    /^\*\*(?:基础 MOD|系统 MOD|行业 MOD|定制 MOD|AI 员工)\*\*\n- (?:暂无已选或可核实的配置项，不代表需要另行购买。|无已确认定制商品；差异功能待评估。)\n?/gm, '',
  ).trim()
  const pending = legacy.indexOf('**待补充的业务能力**\n')
  if (pending < 0) return { summary: legacy, details: '' }
  return {
    summary: legacy.slice(0, pending) + '**待确认范围**\n- 部分业务能力仍需核对现有系统的覆盖范围。',
    details: legacy.slice(pending),
  }
}
