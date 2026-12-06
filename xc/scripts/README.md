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
| 强制自维护 | `MODSTORE_RELEASE_MANIFEST` 指向部署时生成的不可变清单。脚本核对清单与运行实例的完整提交 SHA。 |
| 桌面下载指针发布 | `XCMAX_PUBLIC_SITE_LIVE_ROOTS` 是逗号分隔的远端公开目录。默认目录是 `/var/lib/xcmax-public`。运维先配置对应站点的服务路径并创建目录。桌面发布与回滚备份使用同一组目标。 |

## Archive（归档原则）

- 一次性 / 实验 / 迁移脚本（`import_*`、`verify_*`、`read_*`、`extract_*`、`analyze_*`、`find_*`、`copy_*`、`grid_*`、`migrate_*` 等）一律移入 `archive/<YYYY-MM>/`，顶层只保留被 CI / tests / 文档引用的长期工具。
- 允许目录：`tools/`、`launchers/`、`archive/`（与 `guard-temp-scripts` 门禁一致）。
- 归档前先全仓 grep 确认无业务代码 / workflow / tests 引用，再 `git mv`。

### Archive 2026-08

- 归档到 `archive/2026-08/`：`detailed_test.py`、`read_pdf.ps1`、`smoke_test.py`、`verify_db_copy.py`、`verify_import.py`
- 保留在顶层：`arch_fitness.py`、`build_mod.py`、`deploy.sh`、`health-check.sh`

## Launchers

- [`launchers/test_port.ps1`](launchers/test_port.ps1) — PowerShell TCP 探测（默认 `127.0.0.1:5000`）；可用 `-TargetHost localhost -Port 5000` 等参数。
