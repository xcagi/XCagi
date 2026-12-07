# 官网公共导航维护规则

- 以官网首页现行导航为基准，`header.html` 是唯一编辑入口。所有主菜单、品牌、次级入口和移动菜单从这里同步；不得在单页添加、删除、改名或重新排序。
- 修改模板后执行 `node 成都修茈科技有限公司/partials/sync-navigation.mjs`（仓根执行），并提交生成的静态投影。静态 HTML 避免网络请求失败导致导航丢失，并保留桌面无脚本链接。
- `navigation.css` 是公共导航样式；`loader.js` 负责公共移动菜单交互。页面自己的 CSS 不覆盖公共导航。登录后的 AI 市场工作台导航不属于官网宣传页导航。
- 新增官网页面必须登记到生成器并使用相同投影与资源；隐私政策、独立工具和历史重定向不新增另一套官网导航。
- 回归：`node 成都修茈科技有限公司/partials/sync-navigation.mjs --check`；以及 `cd xc/frontend && npm run test:product-entries`。现有根级 engineering-checks 已执行产品入口回归。
