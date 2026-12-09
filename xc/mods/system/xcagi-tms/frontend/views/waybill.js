export const states = {
  planned: '待调度', dispatched: '待发车', in_transit: '在途', exception: '异常待处理', signed: '已签收', cancelled: '已取消',
}
export const actions = {
  create: '登记运单', dispatch: '调度派车', depart: '确认发车', exception: '登记异常',
  resolve: '处理异常', sign: '登记签收', cancel: '取消运单',
}
export const availableActions = {
  planned: ['dispatch', 'cancel'], dispatched: ['depart', 'cancel'], in_transit: ['sign', 'exception'], exception: ['resolve'], signed: [], cancelled: [],
}
export const fields = {
  create: [
    ['waybill_no', '运单号'], ['origin', '起运地'], ['destination', '目的地'], ['cargo', '托运货物'],
    ['source_ref', '来源单号（选填）'],
  ],
  dispatch: [['carrier', '承运商'], ['vehicle', '车牌或车辆编号']],
  depart: [],
  cancel: [['note', '取消原因']],
  exception: [['note', '异常情况']],
  resolve: [['note', '处理经过与结果']],
  sign: [['recipient', '签收人'], ['proof_ref', '签收凭证编号']],
}
export const limits = {
  waybill_no: 64, origin: 200, destination: 200, source_ref: 200, carrier: 200, vehicle: 200,
  recipient: 200, cargo: 500, note: 500, proof_ref: 500,
}
export function formatTime(value) {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', {hour12: false})
}

export async function request(sdk, path, payload) {
  const init = payload && {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  }
  const response = await sdk.request(path, init)
  if (!response.ok) {
    const statuses = {
      400: '提交内容无效，请检查所填字段。',
      401: '登录已失效，请重新登录。', 403: '当前账号没有此项权限。',
      404: '找不到这张运单。', 422: '提交内容无效，请检查所填字段。',
    }
    const message = response.status === 409
      ? (path === '/waybills' ? '运单号已被使用，请核对原单。' : '运单已变更，请查看最新记录后再操作。')
      : statuses[response.status] || '运输服务请求失败，请重新读取记录。'
    throw Object.assign(new Error(message), {status: response.status})
  }
  return response.json()
}
