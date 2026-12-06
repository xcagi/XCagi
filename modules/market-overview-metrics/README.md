# 已退役：旧市场指标解析器

原路径：`xc/admin-console/src/utils/marketOverviewMetrics.ts`，及仅针对它的原测试 `xc/frontend/src/utils/marketOverviewMetrics.test.ts`。

基线：`31814601784c7ca32b530b98ff844224afeb0dca`。原文件 blob 不变，正式源码与三个 Vite/Vitest 别名删除。代码检索未发现生产调用方；现行市场总览 `MarketOverviewPanel.vue` 直接消费 `xcmaxMarketProxy.adminListCatalog` 并显示真实商品状态计数。保留现行市场页面及 API。

此目录不参加生产构建与正式测试。恢复时由所有者审核需求，按原路径恢复源码、测试与所需别名；归档测试保留原导入以便完整还原。迁移后构建及业务验证待执行，不宣称生产已验证。
