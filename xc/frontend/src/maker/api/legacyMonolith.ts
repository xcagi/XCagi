// 保留历史调用入口，已迁移的端点直接使用同一组模块化实现。
import { clearAuthTokens } from '../infrastructure/storage/tokenStore'
import { admin } from './admin'
import { developer, notifications, templates } from './developer'
import { employees } from './employees'
import { knowledge, openApiConnectors } from './workbench'
import { workflow } from './workflow'
import { setTokensFromAuthResponse } from './shared'
import { authEndpoints } from './legacy-monolith/auth'
import { walletEndpoints } from './legacy-monolith/wallet'
import { catalogEndpoints } from './legacy-monolith/catalog'
import { modEndpoints } from './legacy-monolith/mods'
import { employeeWorkbenchEndpoints } from './legacy-monolith/employeeWorkbench'
import { scriptWorkflowEndpoints } from './legacy-monolith/scriptWorkflows'
import { workbenchEndpoints } from './legacy-monolith/workbench'
import { studioAssetEndpoints } from './legacy-monolith/studioAssets'
import { customerServiceEndpoints } from './legacy-monolith/customerService'

/** @deprecated Prefer modular exports from `./api/index`; retained for compatibility callers. */
export const legacyApi = {
  ...authEndpoints,
  ...walletEndpoints,
  ...catalogEndpoints,
  ...admin,
  ...modEndpoints,
  ...employeeWorkbenchEndpoints,
  ...scriptWorkflowEndpoints,
  ...workflow,
  ...developer,
  ...templates,
  ...notifications,
  ...employees,
  ...workbenchEndpoints,
  ...studioAssetEndpoints,
  ...knowledge,
  ...openApiConnectors,
  ...customerServiceEndpoints,
}

export { setTokensFromAuthResponse, clearAuthTokens }
