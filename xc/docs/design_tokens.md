# XCAGI 跨端设计 Token 契约

唯一数值源：`xc/config/mobile_design_tokens.json`（兼容历史路径）。桌面 Vue/Electron、Flutter、Market 管理端共用该契约，不新增独立 Token 源。

- 原始尺度：颜色、间距、圆角、字号/行高/字重、层级、动效与焦点。
- 语义层：`semantic.light` / `semantic.dark` 描述页面、表面、文本、边框与主色；平台旧有颜色在 `platform_overrides` 中保留，禁止直接改变经确认的视觉值。
- 组件层：`components` 描述可跨端共享的按钮标签、卡片和输入框尺度；Flutter 原生按钮几何等差异继续使用 mobile geometry。
- 桌面：保留企业蓝、办公壳、侧栏和专业模式，通过兼容别名与 Element Plus 映射消费。
- Market：原有 light/dark/基础语义变量及全局主题颜色归入 `platform_overrides.market.profiles`，已有 CSS 变量名保持兼容，精确匹配的值复用共同尺度或登记的其他角色。Element Plus 消费工作台语义；系统主题偏好变化仅在 auto 模式下同步。
- Flutter：AppTheme、MessageAvatarLayout 消费生成值，浅深主题共享原生 Material 卡片、填充按钮、输入框几何。

```sh
node xc/scripts/design/generate-design-tokens.mjs
node xc/scripts/design/generate-design-tokens.mjs --check
```

本仓校验桌面 CSS、Flutter Dart、桌面兼容别名与样式。变更 JSON 时一并更新两个生成文件。独立的 MODstore 工程在运行生成器和对比度检查时将环境变量 `XCAGI_MARKET_SRC` 指向其 `market/src`，同一入口随之生成或校验 Market CSS、主题变量、组件状态与对比度。设置的路径缺失会使检查失败。Flutter 组件和 Market 系统主题另有各自的测试套件。

当前迁移覆盖全局主题变量和上述组件契约；其他页面及 scoped 组件的局部硬编码、完整平台字体/阴影/透明度/组件状态收敛、普通桌面深色主题、视觉对比度与真机仍需逐步迁移和验收。不要将生成通过当作视觉或构建通过。

### Element Plus 通用状态变量映射

两端 Element Plus 均使用既有兼容语义 Token 映射成功/警告/危险状态、表单文本/填充色、禁用态和主色交互梯度；基础组件继续复用框架实现。生成器 `--check` 核对本仓桌面及显式提供的 Market 状态色与主题映射，不允许组件状态散落第二套品牌变量。
