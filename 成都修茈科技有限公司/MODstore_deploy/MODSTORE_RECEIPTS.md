# 商店交付包与客户端回执

本目录的四个服务端模块来自获准迁入的 XCMAX 提交 `fe71b166845b80b6b13dd9f0fb9436925790167c`。原服务端树为 `6b5484b862daed808f661b868b654356f9f27aa1`。同目录的 `MODSTORE_SERVER_LICENSE.txt` 随附原 Apache-2.0 许可和公司版权声明，原许可 blob 为 `aabe6959e562334a3227ccb2bb374bf18665c1b1`。

| 模块 | 源 Git blob | 本仓行为 |
| --- | --- | --- |
| `__init__.py` | `23816a97e7be7592bc7473e5d30d567e899e41f4` | 原包入口 |
| `catalog_archive_integrity.py` | `2a2ad6065c601036952052322afab26bc6e27a28` | 按刊登的 SHA-256 在指定目录定位普通归档文件 |
| `customer_delivery_receipts.py` | `05b98337f493bfc769c7e631bbb64748550db78d` | 保留安装与运行回执的账号、客户端、下载授权、版本、文件摘要、生产轮次和发布证据绑定 |
| `customer_delivery_package.py` | `09f48d171dde24a6dd356cfc3fd7e8ee1f6d71a8` | 适配当前检出的宿主目录 `xc/`，核对实际加载的模块来源，调用宿主现有的 Ed25519 包验证器 |

在宿主环境从 `xc/` 运行 `python -m pytest -q tests/test_ci/test_migrated_modstore_receipts.py`。回归使用临时签名密钥、合成回执和临时目录，覆盖包签名、可信密钥、归档内容变化、安装回执重放、归属错误，以及宿主发布证明缺失时保持未验证状态。

发布签名及主干祖先证明仍由独立的发布身份组件提供。整树门禁、原跨服务业务测试和四个员工包门禁分别保留其验收要求。
