# 仓库脚本与临时工具

根目录下若长期堆积一次性 `.bat` / `.py` / 日志与样例数据，会让仓库难以浏览，也不利于 CI 与新人上手。

**约定（建议）**

- 新的**可重复使用的**启动脚本、迁移工具：优先放在对应子项目内（例如 [MODstore/start-modstore.bat](../MODstore/start-modstore.bat)）。
- 个人或实验用**临时脚本**：放在本目录 `scripts/` 下，并在文件名或本 README 中写一句用途与是否可删。
- 大体积样例、数据库导出、截图：不要提交到 Git；若必须共享，考虑 `misc/` + `.gitignore` 或外部网盘链接。

历史文件若已在根目录且被业务依赖，移动前请全局搜索引用并更新路径。

## 独立部署的运维路径

| 使用场景 | 路径配置 |
| --- | --- |
| 本地 MODstore 商家试点、日更栈、macOS 自启安装 | `MODSTORE_DEPLOY_ROOT` 指向包含 `modstore_server/` 的安装目录。日更服务可直接复用已安装的运行时镜像。安装自启时，元工定义及共享包默认位于该目录同级的 `yuangon/` 和 `packages/`，可用 `MODSTORE_YUANGON_ROOT` 和 `MODSTORE_PACKAGES_ROOT` 指定。 |
| 商家四图验收 | `MODSTORE_PILOT_CHECKLIST` 指向部署方提供的核验脚本。M0 门禁使用其 `--verify` 退出状态。 |
| 公网日更对齐与摘要同步 | `MODSTORE_API_ROOT` 指向远端部署目录。`MODSTORE_REMOTE_PYTHON` 可指定装有 psycopg2 的远端 Python，默认使用 `python3`。拉取 SMTP 配置使用环境凭据或显式的 `DEPLOY_ENV_FILE`。 |
| 官网部署合同测试 | 本仓自己的下载页面、校验器与站点索引直接由本仓测试。`XCAGI_PUBLIC_SITE_CONTRACT_ROOT` 指向受测官网交付目录，`XCAGI_SITE_DEPLOY_WORKFLOW` 指向其部署工作流。跨系统商店合同使用 `XCAGI_MODSTORE_CONTRACT_ROOT` 或 `MODSTORE_DEPLOY_ROOT`。 |
| 独立 CI 合同 | `XCAGI_CI_CONTRACT_ROOT` 指向受测外部控制器的导出目录，包含其 `.github/workflows/` 和配套脚本。 |
| 发布扫描来源校验 | 在受保护控制器随校验脚本安装审批器，或通过受信发布环境指定 `XCAGI_RELEASE_APPROVAL_VERIFIER` 的绝对路径和 `XCAGI_RELEASE_APPROVAL_VERIFIER_SHA256`。审批器继续核对原始运行、证据、SHA 与档案摘要。缺少审批器时发布门禁失败。 |
| 强制自维护 | `MODSTORE_RELEASE_MANIFEST` 指向部署时生成的不可变清单。脚本核对清单与运行实例的完整提交 SHA。 |
| 官网制作 Token 快照 | 宿主默认写入 `/var/lib/xcmax-public/data/platform_made_tokens.json`。请在商店读取端设置 `XIUCI_PLATFORM_MADE_TOKENS_PATH` 指向同一共享文件。自定义位置时，两端使用相同配置。 |
| 桌面下载指针发布 | `XCMAX_PUBLIC_SITE_LIVE_ROOTS` 是逗号分隔的远端公开目录。默认目录是 `/var/lib/xcmax-public`。运维先配置对应站点的服务路径并创建目录。桌面发布与回滚备份使用同一组目标。 |

## Archive（归档原则）

- 一次性 / 实验 / 迁移脚本（`import_*`、`verify_*`、`read_*`、`extract_*`、`analyze_*`、`find_*`、`copy_*`、`grid_*`、`migrate_*` 等）一律移入 `archive/<YYYY-MM>/`，顶层只保留被 CI / tests / 文档引用的长期工具。
- 允许目录：`tools/`、`launchers/`、`archive/`（与 `guard-temp-scripts` 门禁一致）。
- 归档前先全仓 grep 确认无业务代码 / workflow / tests 引用，再 `git mv`。

### Archive 2026-08

- 2026-08 归档的五个一次性 OCR、PDF 和分库核查脚本，以及 `dev/legacy/smoke_test.py`，已清退；原件可从固定历史提交 [`dc24f174`](https://github.com/xcagi/XCagi/tree/dc24f17479e90770eaff1cac981d422743067eff/xc/scripts) 查阅。现行启动与 GET 路由冒烟使用 `python scripts/dev/smoke_all.py`（从 `xc/` 运行）；业务专项继续使用现行测试。
- 保留在顶层：`arch_fitness.py`、`build_mod.py`、`deploy.sh`、`health-check.sh`

## Launchers

- [`launchers/test_port.ps1`](launchers/test_port.ps1) — PowerShell TCP 探测（默认 `127.0.0.1:5000`）；可用 `-TargetHost localhost -Port 5000` 等参数。

## 已清退的迁移与测试入口

- 旧 V2 批量生成、迁移、替换路由和迁移完成度脚本及其生成映射只服务于历史 `e:/xc` 工作树，不用于现行宿主工程；原件见 [固定历史提交](https://github.com/xcagi/XCagi/tree/b65d8cb7cb37590a7e641ef9767d3e49e422ee41/xc/scripts)。现行结构核验继续使用 `python scripts/dev/ssot_cli.py gate --product` 和既有业务回归。
- 原 `dev/test_fast.py` 隔离名单为空，已清退脚本与空名单。本地如需复现其环境，在 `xc/` 中执行 `XCAGI_SKIP_LEGACY_COMPAT_ROUTES=1 INTENT_BENCHMARK_RUN=1 python -m pytest tests/ -p no:cacheprovider -q`（可追加 pytest 选择器）；根 CI 的业务回归与证据要求保持不变。
- 旧开发机一次性 OCR 表格实验（`ocr_table_final.py`、`ocr_table_improved.py`、`ocr_table_inference.py`、`ocr_table_with_merge.py`、`hybrid_table_recognition.py`）及固定目录 PDF 提取脚本 `extract_all_pdf.py` 已从当前源码清退；原件见[固定历史提交](https://github.com/xcagi/XCagi/tree/d8ec64c17471d69bcd3959d139b9be503965d9c6/xc/scripts)。现行扫描件及表格识别继续使用 `app/application/elt/table_structure_ocr.py` 与现有 ELT 接入、正式回归，不以实验脚本作为业务入口。
