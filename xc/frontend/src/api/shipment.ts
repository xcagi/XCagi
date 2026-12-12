import { readWithDeadline } from '@/utils/readDeadline'
import { api } from './core'
import type { ApiResponse } from '@/types/api'
import { resolveErpApiPath } from '@/utils/erpDomainPaths'

/** 出货记录行（出货管理 AI 员工打印后拉取用） */
export interface ShipmentRecordRow {
  id?: number
  purchase_unit?: string
  model_number?: string
  product_name?: string
  quantity_tins?: number
  status?: string
  created_at?: string | null
  printed_at?: string | null
}

/** 用于发货预览补全的产品元信息（与 /api/products/list 单行对齐） */
export interface ShipmentProductMeta {
  name?: string
  product_name?: string
  price?: number
  unit_price?: number
  tin_spec?: number
  specification?: number
  spec?: number
}

export interface OrderNumberResult {
  order_number?: string
  next_number?: string
}

const ORDER_NUMBER_CANDIDATES = [
  '/api/shipment/orders/next_number?suffix=A',
  '/orders/next_number?suffix=A',
  '/api/orders/next_number?suffix=A',
]

export const shipmentApi = {
  /** 发货预览补全：按型号查询产品元信息（保持宿主 /api/products/list 路径，与原有裸 fetch 行为一致） */
  getProductMetaForPreview(params: { model: string; unitName?: string }, signal?: AbortSignal): Promise<ApiResponse<unknown[]>> {
    const query: Record<string, string | number> = {
      keyword: params.model,
      model_number: params.model,
      page: 1,
      per_page: 20,
    }
    if (params.unitName) {
      query.unit = params.unitName
    }
    if (signal) return api.get<ApiResponse<unknown[]>>('/api/products/list', query, { signal, retry: false })
    return api.get<ApiResponse<unknown[]>>('/api/products/list', query)
  },

  /** 三个地址共享同一预留操作。只有明确不支持该路由时才切换地址。 */
  async fetchNextOrderNumber(isCurrent: () => boolean = () => true): Promise<string> {
    return readWithDeadline(async signal => {
      for (const url of ORDER_NUMBER_CANDIDATES) {
        if (signal.aborted || !isCurrent()) return ''
        try {
          const data = await api.get<ApiResponse<OrderNumberResult> & { order_number?: string }>(url, {}, { signal, retry: false })
          const orderNo = String(
            data?.data?.order_number || (data as { order_number?: string })?.order_number || data?.data?.next_number || '',
          ).trim()
          return data?.success !== false ? orderNo : ''
        } catch (error) {
          const status = (error as { status?: number } | null)?.status
          if (status !== 404 && status !== 405) return ''
        }
      }
      return ''
    }, 12_000, '获取单号超时').catch(() => '')
  },

  /** 打印完成后拉取出货记录 */
  getShipmentRecordsForUnit(purchaseUnit: string): Promise<ApiResponse<ShipmentRecordRow[]>> {
    const q = encodeURIComponent(String(purchaseUnit || '').trim())
    return api.get<ApiResponse<ShipmentRecordRow[]>>(resolveErpApiPath(`/api/shipment/shipment-records/records?unit=${q}`))
  },
}

export default shipmentApi
