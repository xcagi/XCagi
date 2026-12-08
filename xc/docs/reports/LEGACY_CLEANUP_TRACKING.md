# Legacy 与 Archive 代码清理追踪

## 当前状态

2026-12-07 按 `f2fa43ce9` 的 Git 树复核，`app/legacy/` 剩 5 个 Python 业务模块，均在 `routes/`，不含两个 `__init__.py`。此前记录的 17 个路由模块属于历史快照。`app/fastapi_routes/`、`app/routes/`、`app/services/` 下的 `archive_*.py` 数量为 0。

| 目录 | 模块数 | 当前调用或用途 |
| --- | ---: | --- |
| `routes/` | 5 | `mounts/__init__.py` 导出 `legacy_compat.register_legacy_compat_routes`。该函数注册 `xcagi_compat` 域路由聚合、`sidebar_capability_compat` 侧栏别名和 `xcmax_personnel_compat` 管理端人员入口。`mounts/business.py` 在客户 Mod 未提供考勤接口时选用 `taiyangniao_attendance_compat`。 |
| `lan/` | 0 | 旧包退役；LAN 门面登记由 `app/application/lan_app_service.py` 提供，Mod 宿主 SDK 与解耦状态共用该实现。 |
| `documents/` | 0 | 宿主直接使用原生发货单生成器。旧资源入口供兼容调用，工作簿实现与正式入口共用。 |
| `chat/`、`workflow/` | 0 | 空子包初始化文件已清退；保留禁止旧工作流执行器的负控检查。 |

退役时按[兼容模块登记表](../../app/legacy/README.md)核对相应退出条件。静态检查需覆盖直接导入和按模块名加载的调用，例如 [Mod 宿主服务](../../app/mod_sdk/host_services.py)。

## 2026-12-08 局部收敛

- 物理视图、Planner 页面及客服页面三处严格布尔清单配置探针复用 `mod_views_compat._manifest_config_flag_enabled`，保留各自开关优先级、目录定位、未知 Mod 强制开启限制、非对象 JSON 的原 AttributeError、可恢复读取失败返回 False 与无缓存合同。固定基线 `640c066e1b213`，真实临时文件与替身定位/异常/开关的摘录隔离对照 292 项通过（pytest 0.57s，探针 SHA256 `80ad74d140e0481bc7bc7e70e764d32260ad1001044b0e7e787b25c043db4f26`）；新增 84 项原仓回归待执行。外部动态消费者、完整宿主与独立评审待核，非原子临时范围见 #175。未修改安装、授权、数据或原页面接口。

- 市场前端保留 `legacyApi` 调用入口，知识库、OpenAPI、通知、模板、开发者、员工、工作流和管理端的 147 个方法直接复用现行域 API。移除这 8 个域的副本和一份重复的请求辅助文件。仍有独立行为的市场模块沿用原合同。市场 API、旧入口和 HTTP 客户端 387 项通过。
- 宿主静态路由与 SPA 共用 8 个根资源的文件查找与媒体类型。保留各模式的可用来源，缺件返回 404。两种挂载方式、构建目录、公开目录及员工名录源目录的 16 组 HTTP 回归通过。
- 运行、派工、重拆、审批、计划选择、工具定义和浏览器回执共用历史兼容的 JSON 摘要。工作区偏好、库存查询、交易与认知回读共用宿主 Mod 上下文恢复。运行账本与执行队列共用已有的建表检查，每个仓储仍使用自己原有的表和事务。隔离 SQLite 与 PostgreSQL 16.2 的 16 项建表并发与恢复回归通过。
- 企业子任务在尚未指定动作时，工具目录仅用于冻结可选动作。原目录的第 257 项曾触发必需能力上限并阻断企业派工。原企业结果回读测试在同一隔离环境由 3/13 转为 13/13 通过。显式动作清单、已绑定合同、实际执行授权和原有数量上限继续按各自合同核验。

- 审批、模型付费、ERP 域与 LAN 四处逐字同构的安装探针收敛至既有 `mod_source_paths.is_bridge_mod_installed`，保留各自公开无参函数、全局禁用优先、目录回退、调用顺序及原异常边界；不改安装、授权或数据写入。Planner 的两阶段异常回退与 NeuroBus 热路径保持独立。固定基线 `748fa4ca3862`，摘录隔离对照 56 项通过（pytest 0.14s，探针 SHA256 `946afa4804fe4a9bf1d87cc026436426591c14575d4a4ff9581521ea58a02899`），新增 56 项原仓回归待执行；共享工程状态分支缺失、正式租约、完整宿主回归及独立评审待核（#175）。

- 审批、模型付费、NeuroBus、ERP 域及 LAN 五处逐字相同的只读清单读取函数体收敛至既有 `mod_source_paths.read_bridge_manifest`，保留原无参包装及各自定位契约、异常边界、NeuroBus 注册别名；不改卸载验证、安装、授权、配置判断或写入。固定基线 `2c77e99eef75`，摘录隔离真实临时文件与替身定位器 66 项通过（pytest 0.20s，探针 SHA256 `472970c35ca4a0b85d5441806864420b16bbb923941e2f88b9cc80779cf2e663`），新增 66 个原仓回归节点未执行，完整宿主、外部动态消费者与独立评审待核（#175）。

- 审批、模型付费、Planner 页面、LAN 门面共用原 `mod_source_paths.resolve_registered_or_source_mod_dir` 定位，清退四处重复的已登记清单优先、编辑源回退逻辑，保留无参包装及原异常边界；不加入磁盘扫描、不改安装状态、开关、权限或数据。固定基线 `639bef0132` 四段函数体归一化逐字一致；本轮摘录对照 40 项通过（真实临时目录与替身管理器、来源异常），新增 32 项正式仓内回归未执行。#1348 的不同目录定位契约保持独立，待正式回归与审核（#175）。

- NeuroBus 诊断门面复用既有 `mod_views_compat._resolve_mod_dir`，删除独立登记目录、磁盘扫描与编辑源回退实现，保留原无参包装、handler_registry 引用及异常边界。不改变总线注册、执行及权限；固定 main `639bef013` 两函数摘录隔离 62 项通过（真实临时目录及替身管理器），新增 9 项原仓回归待执行（#175）。

- Computer Use 复用既有浏览器/屏幕证据摘要 `app.domain.browser_receipt.evidence_hash`，清退独立 JSON SHA-256 实现及无用导入；保留 `_fingerprint` 别名和原三个调用点，旧租户目录、请求文件名、参数摘要及异常合同不变。固定 main `4e935e059` 两函数摘录对照 76 项通过，含 48 组真实临时文件旧摘要读回；新增 11 项原仓回归待执行。未改授权、物理执行、设备锁、回执写入及禁止盲目重放规则（#175）。

- Agent Runtime 复杂度识别的初始化冻结和运行期动态开关共用原模块内单一否定名单判定，移除重复环境变量解析；保留未设置、空及未知值开启、四种显式否定值关闭、已冻结关闭不因环境开启而重启、运行期停用不清除历史等原合同。固定生产 blob `8f19f8bd` 的摘录隔离对照 300 项通过（实际环境变量、替身评估器）；新增 8 组正式 SQL 回归未执行。未修改独立记忆采集、权限、账本和预算（#175）。

## 2026-12-07 局部收敛

- Agent Runtime 终态回写开关复用 `app.utils.deployment.env_flag(default=True)`，移除重复真值集合和解析逻辑，保留未设置开启、显式空/未知关闭、动态读取及原函数入口。独立的 `memory_capture_enabled` 仍使用原否定名单和单任务退出，未迁移至真值开关；计量、授权及写入逻辑不变。摘录隔离对照 293 项通过；新增 6 组正式回归待原仓执行（#175）。

- Agent Runtime 准入失败回执复用领域层 `base_runtime_result`，移除重复基础字段字典，保留原公开字段集合、错误码、任务 ID、不重试、不回退及独立列表；准入未进入运行阶段，仍不输出 `runtime_completed`。固定基线 `158173db` 的摘录逻辑 60 组等价、序列化及列表隔离对照通过；新增 6 组正式回归尚待执行，不改变授权、任务账本或执行路径（#175）。

- 办公员工包门面保留原无参 `_resolve_mod_dir` 包装，复用物理视图既有目录定位，清退逐字等价的登记目录、磁盘扫描与编辑源回退实现。基线 `89016c66` 的两函数经参数替换逐字一致；75 组临时目录、替身管理器和异常/调用顺序隔离对照通过，新增 8 组正式回归待原仓执行；不改员工注册、授权、执行及发布（#175）。

- 客服页门面保留原无参 `_resolve_mod_dir` 包装并复用 `mod_views_compat._resolve_mod_dir`，删除重复的注册目录、磁盘扫描与编辑源回退实现。固定基线 `c0291e52` 的两段函数经参数替换逐字一致；临时目录与替身管理器的 64 组路径、异常及调用序列对照通过。固定候选 `f27780eb` 的客服页与物理视图两组原仓测试共 26 项通过，含新增 8 组。完整部署与动态外部消费者待验（#175）。[#1192](https://github.com/xcagi/XCagi/pull/1192)

- 微信系统摄取服务复用原 `app.utils.deployment.env_flag` 判定无作用域写入许可，与 ORM 判定共用同一解析；保留默认拒绝、空心跳、显式租户、幂等及系统认证合同。隔离摘录对照 1260 组通过；新增 25 项正式 SQLite 回归尚待原仓执行（#175）。

- 租户迁移开关的两处重复布尔解析复用 `app.utils.deployment.env_flag`：`app/infrastructure/tenant_scope.py` 保留原私有 `_truthy_env` 别名，`app/db/tenant_filter.py` 的无作用域写入开关直接复用该实现。不改变应急停用过滤器的较窄取值集合、已授权企业强制隔离、无租户读空及默认拒绝写入。基线与候选的五个核心模块按 Git blob 核对，在最小 ORM 模型和临时 SQLite 独立回读分别通过 28 项隔离测试；原仓新增 28 项参数回归及完整回归仍待执行。

- Planner 工具与原生工具门面复用 `app.utils.deployment.env_flag`，两个旧私有导入别名和公开门面继续可用。禁用优先、显式开启和安装／清单回退经两个选择器的 20 组参数用例核对。七个完整 Planner、后端和部署模块 197 项通过、0 跳过（#1050）。

- 基线 `f2fa43ce9` 有 16,997 个跟踪文件。按 Git blob 比较其中 10,977 个 `.py`、`.js`、`.jsx`、`.ts`、`.tsx`、`.vue` 文件，发现 19 组逐字相同的内容，涉及 194 个路径。包初始化文件、已生成的名录投影、可单独安装的员工包和历史商品版本均计入此数。单文件内部及不同文件中的相同函数需另行核对。
- 数据对接中心的两个 HTTP 路由模块和工作流工具共用部署开关及企业版资格判断。HTTP 路由共用登录用户 ID 提取和业务错误转换，同时保留各自的 FastAPI 依赖覆盖入口，方便分别挂载和测试。
- 交付状态和行业配置通过同一个 `installed_mod_ids` 读取本地库存。先读加载列表再扫描磁盘，输出按磁盘顺序追加仅已加载的 ID。首启流程的「已加载列表为空才扫描」和按账号可见的模块目录有各自的调用契约。
- 发货模板选择、最近发货商品回查和内部编号模式共用客户名称匹配规则，保留括号内的分支名称。导入预览先移除括注，再调用同一规则处理公司词和标点。
- NeuroBus 诊断与处理器注册门面删除两处私有 `_truthy_env` 重复实现，四个开关调用统一至 `app.utils.deployment.env_flag`；保留公开门面、禁用优先及安装清单回退。候选新增 22 个回归参数场景；实际完整工程验收以对应 PR 回执为准。

- NeuroBus 领域处理器注册门面直接复用诊断门面既有 `_read_manifest`，清退重复 JSON 读取实现，保留公开入口、动态目录、原异常合同；新增 10 个文件与异常回归场景，正式结果以 PR 原件为准。

- 客服页 Mod 门面 `app/mod_sdk/customer_service_pages_compat.py` 清退私有 `_truthy_env` 的重复实现，两处开关复用 `app.utils.deployment.env_flag`（保留私有别名）；公开门面及安装清单读取不变。隔离摘录对照 1183 组通过，新增正式回归 12 场景待原仓执行。

- Excel、商品、发货和订单兼容路由移除 26 处回执重复判定，直接传递统一执行器的公开正文与 HTTP 状态。订单创建成功沿用 201，批量发货沿用原序列化规则。

## 历史清理计划

以下保留各阶段制定时的候选项、验收规则和执行记录。文中的“待删除”“进行中”和路由数均对应当时的版本。

**决策依据**：
- 静态引用：`rg "from app\.legacy\." app scripts tests MODstore` 等
- 运行时遥测：`scripts/dev/legacy_usage_report.py --since 168` 输出的近 7 天调用记录
- 路由契约：`scripts/tools/check_openapi_consistency.py` 的快照 diff

**删除准入规则**：静态引用 = 0 **且** 近 7 天遥测 count = 0 才能真正 `rm`。

---

## 历史 `app/legacy/` 文件清单

### Phase 1 — 零引用，立即删除（low 难度）

- `app/legacy/_fix_thinking.py`：本地一次性修补脚本，针对已删除的 `backend/planner.py`，无任何引用。状态：待删除。
- `app/legacy/ai_model_registry.py`：仅被自身模块 test 引用，已在 `conftest.py collect_ignore` 中排除。状态：待删除。
- `app/legacy/chat_idempotency.py`：`/api/chat` 幂等缓存的旧实现，无引用。状态：待删除。
- `app/legacy/http_rate_limit.py`：简易频率限制，无引用。状态：待删除。
- `app/legacy/http_request_context.py`：与 `app/http/request_context.py` 并存造成混淆，无引用。状态：待删除。
- `app/legacy/llm_circuit_breaker.py`：LLM 熔断桩实现，无引用。状态：待删除。
- `app/legacy/torch_runtime_env.py`：torch 环境兼容辅助，无引用。状态：待删除。
- `app/legacy/template_api.py`：DeprecationWarning shim 指向 `app/fastapi_routes/template_api.py`。状态：待删除。

### Phase 3 — 中等难度，迁入目标分层

- `app/legacy/workspace.py` → `app/infrastructure/workspace.py`；replaces `app/mod_sdk/workspace.py` 的 re-export。
- `app/legacy/request_active_mod_ctx.py` → 合并到已存在的 `app/request_active_mod_ctx.py`。
- `app/legacy/request_client_mods_ctx.py` → `app/infrastructure/request_context/client_mods.py`，更新 `app/shell/mod_business_scope.py`。
- `app/legacy/attendance_convert.py` + `app/legacy/attendance_paths.py` → `app/shell/taiyangniao_attendance/` 既有实现。
- `app/legacy/document_template_service.py` → 与 Phase 2 `archive_templates_legacy` 合并到 `app/application/document_template_app_service.py`。
- `app/legacy/price_list_docx_export.py` + `app/legacy/sales_contract_excel_generate.py` → `app/infrastructure/documents/`。
- `app/legacy/customers_excel_import.py` + `app/legacy/products_bulk_import.py` → `app/application/import_app_service.py`。
- `app/legacy/shared_utils.py` + `app/legacy/product_db_read.py` → `app/infrastructure/products/`。
- `app/legacy/excel_schema_understanding_service.py` + `app/legacy/excel_text_to_pandas.py` → `app/infrastructure/excel/`。
- `app/legacy/schema_auto_init.py` → `app/infrastructure/db/schema_auto_init.py`（修正 `parents[1]/scripts` 路径漂移）。
- `app/legacy/tools_directory_compat.py` + `app/legacy/ai_tier.py` → `app/domain/ai/`。

### Phase 4 — 枢纽模块（high 难度）

- `app/legacy/planner.py`（393 行）→ `app/application/workflow/planner.py` 吸收 `chat` / `chat_stream_sse_events`。
- `app/legacy/tools.py`（1097 行）→ 按工具组拆到 `app/application/tools/<group>.py`，暴露 `get_tool_handler` 注册表。
- `app/legacy/runtime_context.py`（417 行）→ `app/domain/context/session_context.py` + `app/infrastructure/excel/header_detection.py`。

### Phase 5 — 基础设施（high 难度）

- `app/legacy/llm_config.py` → `app/infrastructure/llm/client.py`（消除全局状态，改为 DI）。
- `app/legacy/database.py` + `app/legacy/mod_database_url.py` → `app/infrastructure/db/sync_engine.py`。
- `app/legacy/db_read_auth.py` + `app/legacy/db_write_auth.py` → `app/infrastructure/auth/db_token.py`。

---

## 历史 `archive_*` 路由/服务清单

### Phase 2 — 按域拆分

- `app/fastapi_routes/archive_gap_batch1.py`（2187 行）→ 拆到 `ai_kitten.py` / `ai_qclaw.py` / `ai_intent.py` / `ai_chat_unified.py` / `ai_approval.py` / `ai_misc.py`。URL 不变。
- `app/fastapi_routes/archive_gap_batch2.py`（2358 行）→ 同上；`register_gap_batch2_history_fallback` 搬到 `app/fastapi_routes/spa_fallback.py`。
- `app/fastapi_routes/archive_explicit_proxy.py`：保留的工具函数 `url_rule_to_openapi_path` / `normalize_path_template` 搬到 `app/utils/openapi_path.py`。
- `app/routes/archive_templates_compat.py` + `app/services/archive_templates_legacy.py` → `app/application/document_template_app_service.py`。
- `app/services/archive_tools_legacy.py`（2376 行）→ 与 `app/legacy/tools.py` 去重合并到 `app/application/tools/`（Phase 4 联动处理）。

---

## 历史进度记录

### Phase 0 — 已完成

- 修复 `app/fastapi_routes/xcagi_compat.py` 中对缺失的 `app.legacy.product_name_resolve` 的惰性 import，改为返回 501。
- 新增 `app/legacy/_deprecation.py`：`emit_legacy_usage` + Prometheus counter `fhd_legacy_module_usage_total` + JSONL 日志 `logs/legacy_usage.log`。
- `app/legacy/__init__.py` 增加 `__getattr__` 钩子，首次属性访问触发遥测。
- `archive_gap_batch1.py` / `archive_gap_batch2.py` 顶部定义 `_emit_archive_gap_load_log`，模块加载末尾调用，输出承载路由数。
- 新增 `scripts/dev/legacy_usage_report.py`：解析 JSONL 生成调用方/模块/次数报告，支持 `--since` 与 `--json`。
- 新增本文档 `docs/reports/LEGACY_CLEANUP_TRACKING.md`。

### Phase 1 — 已完成

已删除（均确认零引用，smoke test 通过）：

- `app/legacy/_fix_thinking.py`
- `app/legacy/ai_model_registry.py`
- `app/legacy/chat_idempotency.py`
- `app/legacy/http_rate_limit.py`
- `app/legacy/http_request_context.py`
- `app/legacy/llm_circuit_breaker.py`
- `app/legacy/torch_runtime_env.py`
- `app/legacy/template_api.py`

### Phase 2 — 已完成（archive_ 命名全部清除，史上最大 URL 契约稳定性验证）

- Phase 2A: intent / chat-unified / test 路由拆到 `app/fastapi_routes/ai_intent.py`。
- Phase 2B: kitten 路由拆到 `app/fastapi_routes/ai_kitten.py`（13 条路由）。
- Phase 2C:
  - qclaw 路由拆到 `app/fastapi_routes/ai_qclaw.py`（含 `_QCLOW_RUNTIME_STATE` 的权威位置）；
  - SPA history fallback 移到 `app/fastapi_routes/spa_fallback.py`（`register_spa_history_fallback`）；
  - `app/fastapi_routes/archive_explicit_proxy.py` 的工具函数移到 `app/utils/openapi_path.py`，archive 文件删除；
  - `app/routes/archive_templates_compat.py` → `app/routes/document_templates_compat.py`；
  - `app/services/archive_templates_legacy.py` → `app/services/document_templates_service.py`；
  - `app/fastapi_routes/archive_gap_batch1/2.py` → `app/fastapi_routes/legacy_gaps_batch1/2.py`（删除 archive 命名，tag 改为 `legacy-gaps-batch1/2`）；
  - 所有 `archive_` 命名的运行时 Python 模块已全部清除（仅遗留 `app/services/archive_tools_legacy.py`，与 legacy/tools.py 关联，推到 Phase 4 联动处理）；
  - 总路由数从 536 → 536（零 URL 契约变化），前端零改动；
  - 新增域外脚本 `scripts/route_inventory_diff.py`、`scripts/check_openapi_consistency.py`、`scripts/dev/smoke_all.py` 的 import 已同步更新。

**遗留工作**（记为 Phase 2D 待跟进）：`legacy_gaps_batch1/2.py` 仍承载约 170 条路由，分散在 auth/users/conversations/inventory/purchase/report/performance/products/skills/mp/traditional-mode/templates/system/database 等 14+ 业务域。真正按域彻底拆分、删除 `legacy_gaps_batch*.py` 需额外 3-5 个迭代完成。

### Phase 3 — 进行中

**已完成**:

- `app/legacy/workspace.py` → `app/infrastructure/workspace.py`（legacy 文件转为 shim）；`app/mod_sdk/workspace.py` 改为直接引用新位置。
- `app/legacy/request_active_mod_ctx.py` → 统一到已存在的 `app/request_active_mod_ctx.py`，**legacy 文件已删除**；5 处 import（`scripts/verify_mod_db_routing.py`、`app/shell/mod_row_scope.py`、`app/legacy/mod_database_url.py`、`app/legacy/db_write_auth.py`、`app/legacy/db_read_auth.py`）已切到新位置。
- `app/legacy/request_client_mods_ctx.py` → `app/infrastructure/request_context/client_mods.py`（legacy 文件转为 shim）；`app/shell/mod_business_scope.py` 改为直接引用新位置。
- `app/legacy/ai_tier.py` → `app/domain/ai/tier.py`（legacy 文件转为 shim）；`app/fastapi_routes/xcagi_compat.py` 与 `app/fastapi_routes/code_editor.py` 改为直接引用新位置。
- `app/legacy/tools_directory_compat.py` → `app/domain/ai/tools_directory.py`（legacy 文件转为 shim）；`app/fastapi_routes/xcagi_compat.py` 改为直接引用新位置。

**Phase 3B 待跟进**（打 shim 的代价大、行为较重，与 Phase 4 枢纽迁移相关）：

- `app/legacy/document_template_service.py` — 被 `app/fastapi_routes/document_templates.py` 与 `app/legacy/price_list_docx_export.py` 使用，涉及内建模板 metadata 注册表，建议与 Phase 4 tools 迁移一起重构到 `app/infrastructure/documents/builtin_template_registry.py`。
- `app/legacy/price_list_docx_export.py` + `app/legacy/sales_contract_excel_generate.py` — 已被 `app/infrastructure/documents/price_list_generator.py` 调用，Phase 3B 直接合并到后者。
- `app/legacy/customers_excel_import.py` + `app/legacy/products_bulk_import.py` — 仅被 `app/fastapi_routes/xcagi_compat.py` + `app/legacy/tools.py` 使用；应随 Phase 4 tools 拆分一起迁到 `app/application/import_app_service.py`。
- `app/legacy/shared_utils.py` + `app/legacy/product_db_read.py` + `app/legacy/excel_schema_understanding_service.py` + `app/legacy/excel_text_to_pandas.py` + `app/legacy/schema_auto_init.py` + `app/legacy/attendance_*` — 外部引用少或零（主要在 legacy 内部 + `tests/backend_legacy/`），Phase 3B 可集中打 shim 或在 Phase 6 与 `tests/backend_legacy/` 一并删除。

### Phase 4 — 已完成（适配层到位 + 最后的 archive 文件消失）

- `app/services/archive_tools_legacy.py` → `app/services/tools_execution_service.py`（2376 行文件更名，最后一个 `archive_*` 命名运行时模块消失）；`app/routes/tools.py` 同步更新。
- 新增应用层 / 领域层适配 facade，`xcagi_compat.py` 与应用服务不再直接引用 `app.legacy.*` 的枢纽模块：
  - `app/application/workflow/legacy_chat_adapter.py` 包裹 `chat` / `chat_stream_sse_events`；
  - `app/application/tools/__init__.py` 包裹 `execute_workflow_tool` + lazy `handle_price_list_export`；
  - `app/domain/context/session_context.py` 包裹 `runtime_context` 的核心 API；
- 同步更新 `app/fastapi_routes/xcagi_compat.py`、`app/application/workflow/planner.py`、`app/application/ai_chat_app_service.py` 的 legacy.* 引用点。

**Phase 4B 待跟进（真正功能切分）**: 依赖面已经清理干净，后续可以在 facade 内部逐步替换实现，把 `app/legacy/tools.py`（1097 行）按 `products/orders/excel/materials/wechat/ocr/print` 工具组拆到 `app/application/tools/<group>.py`；把 `app/legacy/runtime_context.py`（417 行）拆成 `app/domain/context/session_context.py` 实体 + `app/infrastructure/excel/header_detection.py`；把 `app/legacy/planner.py`（393 行）收敛到 `app/application/workflow/planner.py`。每次拆分只需在适配器内部换实现，外部 import 不变。

### Phase 5 — 已完成（DB / LLM 基础设施适配层到位）

- 新增 `app/infrastructure/db/sync_engine.py`（同步引擎 + `resolve_database_url_for_active_mod` + mode 切换 facade，`__getattr__` 延迟转发任何其它 legacy.database 符号）。
- 新增 `app/infrastructure/auth/db_token.py`（DB token 读/写校验统一入口）。
- 新增 `app/infrastructure/llm/client.py`（LLM client + mode 切换 facade，`__getattr__` 延迟转发）。
- 调用点同步更新：`app/fastapi_routes/xcagi_compat.py`（3 组 import）、`app/fastapi_routes/fhd_meta.py`（DB token）、`scripts/verify_mod_db_routing.py`、`scripts/dev/checks/check_product_db.py`。
- 烟测：整机启动 `create_fastapi_app()` 成功，总路由数仍为 536，所有新 facade 可正常 import。

**Phase 5B 待跟进**: 把实现从 `app.legacy.{database,mod_database_url,db_read_auth,db_write_auth,llm_config}` 吸收到 infrastructure 对应模块内部，删除 legacy 文件。外部 import 已是 `app.infrastructure.*`，所以 Phase 5B 只需改实现文件本身，不再需要大范围调用点修改。

### Phase 6 — 已完成（看守规则 + 发布说明落地）

- 新增 `.cursor/rules/no-legacy-archive-names.mdc`：在 Cursor 中 `alwaysApply: true` 硬性禁止：
  - 新增 `app/legacy/*` 非 shim 文件；
  - 新增任何 `archive_*` 命名的运行时文件；
  - 代码里 `from app.legacy.X import ...`；
  - 绕过 `app/application/tools/`、`app/domain/context/session_context.py`、
    `app/application/workflow/legacy_chat_adapter.py` 等适配器直接访问 legacy。
- `CHANGELOG.md` Unreleased 段新增 "技术债务清理" 总条目，总结 Phase 0-6 的落地项。
- 烟测整机启动（`create_fastapi_app()`）成功：
  - 总路由数 536，与清理前数字严格一致（URL 契约零变化）；
  - Phase 2 搬迁的 29 条关键 URL 全部健在（`/api/ai/test`、`/api/ai/chat-unified{,/batch}`、
    `/api/ai/intent/test`、`/api/intent/{health,predict,predict_batch,-packages,-packages/{package_id}}`、
    `/api/ai/kitten/*` 13 条、`/api/ai/qclaw/*` 7 条、SPA fallback）；
  - SPA fallback 位置为 535（等于 `total-1`），保持最后注册的不变量；
  - 20 个新建的 domain / application / infrastructure / fastapi_routes / utils / services / routes
    模块全部可 import。

### 终态吸收（Phase 3B/4B/5B 一次性落地）— 已完成

这一轮将下列旧枢纽与基础设施实现迁入目标层，清退了当时的转发模块和 `tests/backend_legacy/`。

**新目标层模块**（实现主体,非 re-export）：

- **Application 层**
  - `app/application/tools/workflow.py`（1000+ 行）——
    吸收自 `app/legacy/tools.py`,承载 `get_workflow_tool_registry`、
    `execute_workflow_tool`、`handle_excel_analysis`、`_handle_import_excel_to_database`、
    `_infer_product_field_mapping` 等全部工作流工具实现;
  - `app/application/tools/__init__.py`——facade,对外只暴露
    `execute_workflow_tool` / `get_workflow_tool_registry` 等 5 个公共 API,
    `__getattr__` 为 backend 清理时丢失的 `handle_price_list_export` 等抛显式 ImportError;
  - `app/application/workflow/legacy_chat_adapter.py`（400+ 行）——
    吸收自 `app/legacy/planner.py`,承载 `chat` / `chat_stream_sse_events` /
    `chat_stream_text` / `append_tool_messages` / `reset_planner_tool_dedup_state`,
    直接通过 `app.application.tools` 调用工具,通过
    `app.infrastructure.llm.client` 取 LLM 客户端;
  - `app/application/excel_imports.py` —— 吸收自 `customers_excel_import` +
    `products_bulk_import`。
- **Domain 层**
  - `app/domain/ai/tier.py` —— 吸收自 `app/legacy/ai_tier.py`;
  - `app/domain/ai/tools_directory.py` —— 吸收自 `app/legacy/tools_directory_compat.py`;
  - `app/domain/context/session_context.py`（400+ 行）—— 吸收自
    `app/legacy/runtime_context.py`,承载 `detected_excel_header_row_1based` /
    `enrich_excel_tool_arguments` / `merge_system_prompt` /
    `format_runtime_context_for_llm` 等全部实现。
- **Infrastructure 层**
  - `app/infrastructure/db/sync_engine.py` —— 吸收自 `app/legacy/database.py` +
    `mod_database_url.py`,承载同步引擎、`get_sync_engine`、模式切换与 mod-aware URL;
  - `app/infrastructure/db/mod_database_url.py` —— mod-aware URL 解析独立模块;
  - `app/infrastructure/db/schema_auto_init.py` —— 吸收自 `schema_auto_init.py`,
    修复了 `parents[1]/scripts` 的路径漂移;
  - `app/infrastructure/auth/db_token.py` —— 吸收自 `db_read_auth.py` + `db_write_auth.py`;
  - `app/infrastructure/llm/client.py` —— 吸收自 `app/legacy/llm_config.py`;
  - `app/infrastructure/workspace.py` —— 吸收自 `app/legacy/workspace.py`;
  - `app/infrastructure/request_context/client_mods.py` —— 吸收自 `request_client_mods_ctx.py`;
  - `app/infrastructure/documents/template_registry.py` / `sales_contract_excel.py` /
    `price_list_export.py` —— 吸收自 legacy 三个 document 模块;
  - `app/infrastructure/products/db_read.py` / `customer_matching.py` ——
    吸收自 `product_db_read.py` + `shared_utils.py`;
  - `app/infrastructure/excel/schema_service.py` / `text_to_pandas.py` ——
    吸收自 `excel_schema_understanding_service.py` + `excel_text_to_pandas.py`;
  - `app/infrastructure/attendance/dingtalk_convert.py` / `workspace_paths.py` ——
    吸收自 `attendance_convert.py` + `attendance_paths.py`。

**已删除**：

- 当时的 `app/legacy/` 下 **24 个 shim、包初始化文件和 `_deprecation.py`**
- `tests/backend_legacy/` 整个目录（**35 个文件**）
- `app/fastapi_routes/xcagi_compat.py` 中原对 `app.legacy.planner.get_last_tool_result` /
  `app.legacy.tools.flatten_tool_result_dict_for_client` /
  `app.legacy.product_name_resolve.resolve_product_name_hints` 三处惰性 import
  改为指向应用层 facade 或返回 501(函数在 backend 清理时已丢失)。

**度量总览（含 Phase 0-5 与终态吸收）**：

- 删除的 `archive_*` 命名运行时文件：6 个（`archive_explicit_proxy.py`、
  `archive_gap_batch1/2.py`、`archive_templates_compat.py`、`archive_templates_legacy.py`、
  `archive_tools_legacy.py`）+ 8 个零引用 legacy 文件 = **共 14 个运行时模块下线**（Phase 1/2）。
- 终态吸收删除的 legacy 文件：**26 个**（24 shim + `__init__.py` + `_deprecation.py`）。
- 删除的 tests/backend_legacy 测试文件：**35 个**。
- 累计删除:**75 个文件**(archive + legacy + backend_legacy tests)。
- 新增的分层目标模块：**20 个**（含 domain/application/infrastructure/fastapi_routes/utils）。
- 路由契约变化：**0**（536 → 536）。
- 前端需要改动：**0**。
