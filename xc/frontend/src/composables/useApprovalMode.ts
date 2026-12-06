import { reactive } from 'vue'

/** 自动审批仍受服务端的逐项执行策略约束；full 仅打开当前所有者的工作表授权界面。 */
export type ApprovalMode = 'manual' | 'auto' | 'full'

export interface ApprovalModeState {
  enabled: boolean
  mode: ApprovalMode
}

const STORAGE_KEY = 'xcagi_approval_mode'

function readState(): ApprovalModeState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw) {
      const parsed = JSON.parse(raw) as { enabled?: unknown; mode?: unknown } | null
      // A saved preference cannot renew a retired owner's authorization.
      if (parsed?.mode === 'manual' || parsed?.mode === 'auto') {
        return {
          enabled: parsed.enabled === true,
          mode: parsed.mode,
        }
      }
    }
  } catch {
    // 非浏览器环境 / 隐私模式
  }
  return { enabled: false, mode: 'manual' }
}

/** 模块级单例：跨组件共享同一审批状态。 */
const state = reactive<ApprovalModeState>(readState())

function persist(): void {
  try {
    const preference = state.mode === 'full' ? { enabled: false, mode: 'manual' } : state
    localStorage.setItem(STORAGE_KEY, JSON.stringify(preference))
  } catch {
    // 忽略配额 / 隐私模式错误
  }
}

/**
 * 全局审批模式（Xiaox 风格）：手动、自动与所有者工作表授权界面。
 * 审批记录仍由后端写入审批工作台，本层只控制前端是否自动确认。
 */
export function useApprovalMode() {
  function setEnabled(enabled: boolean): void {
    if (!enabled && state.mode === 'full') state.mode = 'manual'
    state.enabled = enabled
    persist()
  }

  function setMode(mode: ApprovalMode): void {
    state.mode = mode
    persist()
  }

  return { state, setEnabled, setMode }
}