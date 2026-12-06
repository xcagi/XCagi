# 已退役：自动化方针独立页面

原路径 `xc/admin-console/src/views/AutomationPolicyView.vue`。原页面仅包装 `AutomationPolicyPanel`；正式路由 `/automation-policy` 已重定向到 `xcmax-admin?tab=automation-policy`，现役 `XCmaxAdminView.vue` 继续加载原面板。退役仅移除旧独立包装及其 Vite 别名，不影响正式面板、后端服务或旧 URL。这里保存原始 blob，仅供核对或恢复，不接入生产注册、构建或部署。
