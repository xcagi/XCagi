# 已公开仪表盘 DOM 合约原件（052）

本目录仅包含现行工程门禁固定的两份已公开发行原件，不是完整可部署仪表盘，不应直接作为生产静态资源根目录。未确认发布版本及再分发权限的其他 JS、CSS、数据、图片均不迁入。

2026-12-06 主干 `adf78da2b5fe72d78ab58530aae816f1391171b2` 的 [原公网取件与行为回归](https://github.com/xcagi/XCagi/actions/runs/47645424522/job/146069144554) 已输出以下两项 SHA-256，且原三条仪表盘 DOM 断言成功。经历史源逐字节核对：

| 文件 | 公开发布 SHA-256 | 对应历史源码版本 / Git blob |
| --- | --- | --- |
| XCAGI-Full-Pipeline.html | 5fdd6f27a28504dcf30ccdfb7e0817b726c0e064f1adec566e5636a87c95e4fc | fcf7be673384f2d43a16a31d1e620af8f2758bc5 / c591f9a2d2dea22400d9a4019f018435b0d0f0af |
| docs/xcagi-dashboard/app.js | f4e84a5ef4eb0abab851bd44f3a61805ae1787933cb113905c415b84f389f9e0 | 26c857983e883ef27dc883ef8cf645a448cf1a98 / 265c1f391ebe48cdbf4de0b3a2c00de10ed6f9b7 |

旧固定提交 fe71b166 的 HTML 不符合当前公开 SHA-256，拒绝使用。历史版本只用作原件溯源，不构成运行、CI 或部署依赖。本仓 Git 中的原件是该 DOM 合约的唯一输入；更换公开发行版本须审阅原件和授权、同步更新固定摘要并执行原回归。

完整生产资源仍依原有 `XCAGI_DASHBOARD_ASSETS_ROOT` 发布机制交付，缺件不得宣称完整。剩余资源、完整浏览器及部署回执由 #338 跟踪。
