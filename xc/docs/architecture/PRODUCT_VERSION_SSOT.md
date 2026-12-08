# PRODUCT_VERSION_SSOT

版本演进、发布意图和状态契约唯一目录：[`config/download_release.json`](../../config/download_release.json)。源码候选数字仍由 [`VERSION.md`](../../VERSION.md) 管理；不是公开发布声明。历史世代数从 `release_history` 去重生成，不能取版本尾号、GitHub 记录数或页面常量。

## 来源与边界

| 事实 | 唯一输入 / 派生视图 |
|---|---|
| 演进历史、说明、别名、发布意图 | `download_release.json`；`/data/release-history.json` 与产品线状态由此生成，独立于当前下载指针 |
| 源码候选、工具链映射 | `VERSION.md` → `version_sync.py` / `verify_version_anchors.py` |
| 制品身份与字节 | 原构建 `manifest.json` / `build-info.json`；以完整源码 SHA、build run、SHA-256 绑定，不按版本号猜 |
| 验收 / 晋级 | 原包验收证据及授权；手动清单、Windows interim 和各平台 OTA 分别核对 |
| 公开入口 | `/download-release.json` + 对应 manifest + Windows hotfix；必须读回，404/身份冲突即不可用，不能用历史说明兜底 |
| GitHub Releases | 标签发布流程的下游视图；draft/prerelease/别名不能当独立正式世代，也不能因缺 GitHub 条目否定官网历史 |
| 服务器部署 / 客户运行 | `ops/releases/*.json` 与 health / 安装回执；服务器 SHA 不得写成桌面制品 source_sha |

## 原包生命周期

`release_policy` 定义 `candidate → accepted → published → withdrawn`。每条历史可关联 `deliveries`，逐项包含 product、sku、platform、arch、channel、source_sha、build_run_id、artifact_sha256、signature、notarization、state 与 evidence；版本继承所属历史条目。不同架构/渠道不得合并状态。未知身份不填假值；未对账历史保留 `publication_state=unknown`，不能据此生成已发布数量。

硬中断后已公开的同名安装包只有逐字节一致才可重用。若重新批准的安装包字节不同，发布中止并保留现场；须由发布负责人按原 run/attempt、安装包摘要、目录及消费者访问记录对账。未核清前不得删除或覆盖公开安装包。

尚未冻结 main 原包的源码候选只在 `release_history` 登记 `candidate` 意图并保留 `deliveries` 缺省；生成视图不得据此开放下载、标记验收或晋级。真实构建身份齐全后才录入逐制品记录。

1. **candidate**：从已合入 main 的准确 SHA 构建并冻结字节；源码改动、CI 通过或有安装包均不是发布。
2. **accepted**：同一原包完成声明范围的实机安装、升级、业务、数据保留及失败恢复，记录 `evidence.acceptance`。新 SHA / 重打包不能沿用旧证据。
3. **published**：再关联 `evidence.authorization/publication`，原字节晋级，读回 URL、大小、SHA-256、签名/公证、平台架构和更新元数据。未签名临时交付须有风险接受，禁止进入 stable OTA。
4. **withdrawn**：追加 `evidence.withdrawal`，保留发布与验收历史；撤回某渠道不抹除其他渠道事实。404 只是可用性异常，不能自动推断撤回。

历史 `.6` 手动交付验收成立，范围以原 `manual-download-manifest.json` 为准；它不代表后来同版本的新包、双架构或 OTA 已验收。历史 `.3` 下载说明与 CHANGELOG 发布声明处于不同时间点，制品待对账；`.4` 按 CHANGELOG 补入演进，不补造制品验收。官网历史记录数不等于正式稳定发布次数。前身项目只加入经仓库/制品证据确认的 provenance / aliases，不凭名称补造世代。

2026-10-26 只读核查：公开 `.6` 指针的 `manifest_url` 返回 404，Mac 首页入口关闭；历史手动包与当前 Windows interim 是不同制品。此运行问题仍 open，本次只补历史与治理，不修生产指针、不推进 OTA。

## 消费端接线现状（不是全部发布器已收敛）

| 消费端 | 实际生成 / 发布路径与当前缺口 |
|---|---|
| 官网历史 / 下载 | `product_lines_status.py::generated_views` 复用 `scripts/release/public_release_notes.py` 生成公开脱敏历史；同一展示函数生成版本演进完整 HTML 及首页、下载页的最近产品更新摘要。页面首次访问即可读，联网从 `/data/release-history.json` 刷新；请求失败保留上次历史，明确撤回的记录从列表移除。下载仍核对既有指针与原包 manifest/hotfix，不以历史决定可用性。`generate-download-manifest.py::load_release_history` 已读取同目录。 |
| 发布说明 | 官网 notes 同源；`generate-update-metadata.mjs` 从冻结构建 SHA 读取公开投影；历史构建缺投影时明确显示暂无已核对说明。每日 `docs/changelog/YYYY-MM-DD.md` 的 `## 对外候选说明` 仅接受 `- 新增：…` 等分类短句（新增/优化/修复/安全/架构/移除/交付），禁止复制内部证据、工单、客户数据；候选不等于发布。 |
| 客户端更新 | 桌面 `SKU_UPDATE_URL` 交给 electron-updater。自定义 provider 验证同一份频道清单的 Ed25519 签名，上游按清单选择、校验和安装制品。Windows 未签名候选走临时手动下载。Android 官网 APK 由系统下载安装。iOS 通过已发布的 App Store 版本更新。HarmonyOS 通过华为应用市场的已发布版本更新。 |
| GitHub Release | 桌面构建读取官网同源的发布说明并建立 draft。正式晋级核对完整 Git SHA、版本、构建运行号、Mac 与 Windows 验签回执、安装器 SHA-256、官网与 stable 清单及生产部署前后读回。 |

移动端启动配置和手动检查复用商店的 `GET /api/app/config`，传入平台 `android`、`ios` 或 `ohos`、SKU 和可读取的已安装包构建号。Android 沿用 `latest_android_version` 及 `apk_download_url`，iOS 沿用 `latest_ios_version_name` 及 `app_store_url`。鸿蒙发布方在已上架后提供 `latest_harmony_version_code` 和 `app_gallery_url`（华为应用市场的 HTTPS 应用详情页），可附 `latest_harmony_version_name`、`min_harmony_version_code` 及 `force_harmony_update`。客户端对照本机构建号判断鸿蒙更新，缺少对应平台渠道时展示未配置。

旧 market 下载页已由 `ca8bd212e` 迁出；本次退役无生产消费者的 `xcagiDownloadLinks` 静态猜 URL 工具、专属测试及构建参数/v8上传脚本，现役入口只使用经校验的官网数据。

当前 `deliveries` 校验是目录录入门禁，尚未强制所有桌面发布器消费它。后续须以同一纯生成器输出 OTA/GitHub notes，并让现有晋级入口共用逐制品验收门禁；不新增平行台账。服务器 fresh/reuse/activation/rollback 已增加当前公开指针字节与缺省集合校验，stale immutable 目标必须显式对账，不能偷偷改写；网站复制/激活与 Windows interim 指针晋级共用服务器 publication 锁；interim 另以归档原字节作 CAS、失败只恢复自身替换。其他 stable/OTA 晋级与跨作业回滚仍有独立入口，未宣称全部发布器已收敛。

根级 `.github/workflows/publish-release.yml` 复用唯一官网发布入口：成功的同仓 main Build All Packages 完成、main 发布目录变更，以及每小时第 17 分钟的失败补偿均自动核对当前受审目录；保留 main 手动派发 `run_id` 与 `run_attempt` 作为受控恢复入口。自动发布只接受唯一完整的同版本、同源码、同运行、同尝试、同 SHA-256 的 `official-download` 原包组，每个原包须有独立 `evidence.acceptance` 与 `evidence.authorization`，签名状态和 Mac 公证合格，且原 Windows 验签回执须为 signed。缺少证据、不同构建混用、同版本多个完整组或撤回均不自动晋级；原手动兼容入口不被自动触发借用。官网指针与清单已经指向同一组摘要则不重复上架；同版本冲突或降级则拒绝。发布事务再次校验当前受审目录及实际原包，原锁、回滚和公网回读不变。Windows x64、macOS arm64/x64、Android universal、iOS arm64、HarmonyOS arm64 均须到齐，Mac 同时要求公证。原目录记录上的尝试字段为 `build_run_attempt`。对已存在的同名安装包仅允许复用相同字节。此入口只更新官网下载，设备安装和商店、OTA 的晋级仍由各自原件验收。

官网发布使用服务器现有 publication 锁。服务器在第一次切换指针前，把本次 run/attempt、目标清单和原始快照绑定到 `.xcagi-promotion/publication-state.json`。安装包服务器磁盘 SHA-256、全部公开安装包经公网 HTTPS 流式读回的完整 SHA-256、两个官网 JSON 的公网字节及全部目标的磁盘字节均通过核对后，服务器才持久记录提交。安装包公网校验在 PROMOTE 前完成，使用总计 4800 秒的有界预算（低于远端 5400 秒确认时限），不在中转机重复保存整包；传输中断从头重试且不得拼接失败字节，HTTP 错误、字节不符或预算耗尽均中止事务。真实客户设备安装、升级及恢复仍须独立验收。若进程在提交前中断，下次获准进入服务器发布步骤时先按原归档恢复并读回所有消费者，再为新候选建立快照。恢复途中再次中断也沿用同一归档。首次迁入时若旧归档已分裂且无法确认归属，或恢复时发现第三方写入，发布停止并保留原件供核对。硬中断可能留下已校验的安装包硬链接，同名文件仍须字节一致才可复用。

## 当前版本证据与恢复验收

每轮证据先绑定完整源码 SHA、原构建 run/attempt、原安装器 SHA256、平台/架构/渠道和实际运行身份；未解风险也绑定同一对象。源码合并后须在最终 head 重跑相关验证；原包改变则重新验收。复用[实机协议](../e2e/desktop-real-machine-acceptance-protocol.md)和[空白模板](../e2e/templates/desktop-acceptance-template.md)，不从历史报告复制 PASS，不以未执行项“无 FAIL”放行。

| 检查 | 当前可执行入口（路径相对 `xc/`） | 证明范围及交付前仍需完成的观察 |
|---|---|---|
| 原包、提交、验收、风险一致 | `tests/release_gate/test_build_closure_reports.py`、`tests/release_gate/test_upgrade_rollback_evidence.py`；`scripts/release/build_closure_reports.py` | 验证器拒绝旧 SHA、错 attempt/字节与自报通过；测试本身不是当前包的验收回执。须保留原构建、签名、公证、已安装后端与 UI 身份及本轮未解风险。 |
| 备份与真实恢复 | `tests/test_services/test_database_service.py`、`tests/test_desktop_backup_retention.py`、`tests/test_desktop_backup_scheduler.py` | 临时 SQLite 原生备份/恢复、同秒恢复点、WAL、审计及主体校验；交付机还须对授权旧数据副本执行备份→写入→恢复→回读，对账订单、金额、库存、附件和 Mod，记录两份原始摘要。 |
| 中断、重启、重试唯一效果 | `tests/test_application/test_sales_closed_loop_restart.py::test_sale_process_loss_and_backup_restore_preserve_one_original_effect`、`test_persisted_sales_plan_survives_restart_and_exports_once`（同文件） | 源码+隔离数据：真实业务服务提交前/提交后杀子进程、独立 SQL 核对、新进程原请求重试、真实备份恢复和多进程回读；另一租户不变。最终 head 重跑后仍需在同一安装包做对应业务观察。 |
| 编辑提案多进程与恢复 | `tests/test_security/test_code_editor_authorization.py` | 原 SQL 提案迁移、主体与工作区隔离、并发领取及应用后重试；恢复旧快照保留 `applying/applied` 消费状态。中断中的提案保持待核验，不据旧文件自动重放；仍须以同一安装包核验客户工作区。 |
| 旧 schema 与失败升级 | `tests/test_desktop/test_startup_schema_migration_real_db.py`、`tests/test_desktop/test_startup_schema_migration.py`、`tests/test_desktop/test_run_fastapi_migrate_backup_gate.py`；`tests/test_infrastructure/test_packaged_desktop_runtime_recovery.py` | 真实 SQLite/Alembic 旧 schema 与哨兵数据；磁盘不足/中断是受控注入，不能称真实断电。安装机需保存旧 schema、升级前备份及差异，验证恢复后业务可继续、再次启动无重复迁移。 |
| 离线与诊断 | `tests/test_application/test_offline_login.py`、`tests/test_desktop/test_desktop_runtime_cov.py` | 本地认证和诊断代码回归不能证明整机断网可用；实机断网后核对已授权本地数据、云能力的明确不可用状态，再联网重试无重复执行，并保存脱敏诊断包及失败→恢复日志。 |
| 服务器恢复 | `tests/release_gate/test_postgres_backup_snapshot.py`、`scripts/deploy/fhd-restore-drill.sh` | 原生 PG16 用例仅使用 CI 的显式 disposable 服务 ID；缺服务必须记录 SKIP。COS 命令夹具只验证摘要与失败退出合同；dry-run 不执行恢复。实际恢复需隔离库的原生 `pg_restore`、同快照精确行数与摘要对账，不能拿命令桩或生产库试错代替。 |

源码阶段在最终候选 `xc/` 运行 `uv run --frozen python -m pytest <上表对应测试路径> --junitxml=<本轮输出路径>`，同时保存 `git rev-parse HEAD` 和测试原日志。原生 PostgreSQL 行需配置 `.github/workflows/` 中现有测试作业的 `FHD_TEST_PG_CONTAINER=job.services.postgres.id`；不得填生产容器。安装阶段按实机协议采集原始文件，交由既有原生验收验证器和闭环报告流程核对来源，而非手填 `passed=true`。

没有本轮冻结安装包、客户授权原件、目标 Windows/macOS 实机或独立恢复环境时，相应项保持 UNKNOWN/SKIP，列出所缺对象和上述补测入口；源码结果只登记源码范围。缺证据不能更改 `release_ready`、把 `candidate` 晋级为 `accepted/published`，也不能关闭客户尚未复验的风险。

## 每次贡献与发布

- 修改版本、发布脚本、下载 UI、客户端更新或历史说明时，先核对本目录与原制品证据；只改源，重生成视图，不维护第二份版本表。仓库不保留旧公共指针副本；离线站点聚合只展示发布意图，不能代替线上读回。历史 kind / publication_state 是历史分类，不是当前平台可下载状态。
- 普通服务器/静态部署只能原字节保留已公开桌面指针；缺源则阻断/显示不可用，禁止用服务器 SHA、最大版本、mtime、候选目录或单平台 PASS 重建指针。
- 桌面授权发布先验收原包，再按 product/platform/arch/channel 晋级并读回各视图；GitHub 与官网不一致必须登记差异，不能任选一边覆盖历史。
- 新正式下载指针使用按版本和完整 SHA 固定的 `/releases/builds/<version>/<sha>/manifest.json`。验签记录绑定原安装器摘要。官网和 stable 路径更新前，须核对同次编排记录的 MODstore 和 FHD 生产部署摘要。最终晋级再对照原构建、官网读回、GitHub 资产与生产回执。
- 执行 `python scripts/dev/ssot_cli.py check version product-lines`；后者校验历史身份/别名、逐制品身份与分状态证据、签名门禁及生成漂移。运行对应生成器/回归及 pre-push 门禁。无完整证据的发布保持 open，不能用文档通过代替客户交付。
