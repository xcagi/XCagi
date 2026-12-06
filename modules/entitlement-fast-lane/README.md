# 已退役候选：未挂载的权益快速通道面板

原路径：`xc/admin-console/src/components/admin/EntitlementFastLanePanel.vue`；基线 `31814601784c7ca32b530b98ff844224afeb0dca`。原 Vue blob 不变。当前代码检索未发现任何组件导入、路由挂载或独立注册；现行用户管理入口为 `AdminEntitlementsView.vue`。

仅移出未挂载 UI，不删除权益快速通道后端契约、授权、撤权、CLI、审计、API 客户端或测试，不宣称用户管理已覆盖所有快速通道功能。若未来需要专用 UI，经审查恢复原路径后接入正式页面。迁移后构建及真实业务验证待执行。
