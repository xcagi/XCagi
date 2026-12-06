# 已退役候选：未挂载的权益快速通道面板

原路径：`xc/admin-console/src/components/admin/EntitlementFastLanePanel.vue`；基线 `31814601784c7ca32b530b98ff844224afeb0dca`。原 Vue blob 不变。当前代码检索未发现任何组件导入、路由挂载或独立注册；现行用户管理入口为 `AdminEntitlementsView.vue`。

同时拆出仅服务该面板、没有其他生产调用方的三个前端请求包装及三个类型定义，原文位于 `xcmaxAdmin.fast-lane.ts.txt`。不删除权益快速通道后端契约、授权、撤权、CLI、审计或后端测试，不宣称用户管理覆盖所有快速通道功能。若将来确需该 UI，经审查按原路径恢复 Vue 文件和原前端包装（归档注明插入锚点），复用正式后端并接入正式页面。此次增量变更后构建及真实业务验证待执行。
