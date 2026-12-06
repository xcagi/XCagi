import type { OwnerWorkbook, WorkbookExportRow } from '@/api/agentRuns'
import type { LinkedExcelSheet } from './useChatPersistence'

export type WorkbookSelection = { workbooks: OwnerWorkbook[]; reason: string }

export function selectedWorkbookRows(context: unknown, selected: LinkedExcelSheet[]): WorkbookSelection {
  const empty = (reason: string) => ({ workbooks: [], reason })
  if (!selected.length) return empty('请先在聊天中关联要导出的工作表。')
  if (selected.length > 8) return empty('一次授权最多可导出 8 张工作表，请缩小选择范围。')
  const sheets = (context as { preview_data?: { all_sheets?: unknown[] } } | null)?.preview_data?.all_sheets
  if (!Array.isArray(sheets)) return empty('所选工作表还没有可导出的预览数据。')
  const workbooks: OwnerWorkbook[] = []
  for (const sheet of selected) {
    const found = sheets.find((value, index) => {
      const item = value as { sheet_name?: string; sheet_index?: number } | null
      return item?.sheet_name === sheet.sheet_name && (Number(item.sheet_index) || index + 1) === sheet.sheet_index
    }) as { sample_rows?: unknown[] } | undefined
    const rows = found?.sample_rows
    if (!Array.isArray(rows) || !rows.length) return empty(`“${sheet.sheet_name}”没有可导出的预览数据。`)
    if (rows.length > 128) return empty(`“${sheet.sheet_name}”超过单表 128 行的授权上限。`)
    const valid = rows.every(row => row && typeof row === 'object' && !Array.isArray(row)
      && Object.keys(row).length && Object.values(row).every(cell =>
        typeof cell === 'string' || typeof cell === 'boolean' || (typeof cell === 'number' && Number.isFinite(cell))))
    if (!valid) return empty(`“${sheet.sheet_name}”含有此导出入口尚不支持的单元格。`)
    workbooks.push({ name: sheet.sheet_name, rows: rows as WorkbookExportRow[] })
  }
  return { workbooks, reason: '' }
}
