# 独立 SQLite 存储治理（11）

核对基线：`4674b11c38f63d4e6d33e01a48dbe43c42ddecea`。服从根宪章 P031/P063/I005–I007、ARCHITECTURE §5.1。这里记录已定位的生产入口及迁移边界，不宣称全部独立文件已清退。搜索索引可能滞后；实际列项须以固定提交源码、部署路径、表、唯一写者及调用方复核。

| 已定位入口（相对 xc/） | 分类 | 处置 |
|---|---|---|
| app/db、app/mod_sdk/owned_price_catalog.py、app/mod_sdk/client_primary_erp.py、mods/custom/taiyangniao-pro/backend/{product,customer,attendance}_routes.py、app/application/attendance_import_app_service.py、mods/system/attendance-industry/backend/management_routes.py | 企业商品/客户/考勤业务事实 | 企业正式数据库是目标唯一来源；原 Mod 数据须保全、逐项对账，未经迁移不得删除；现有调用链尚须复验 |
| app/domain/shared_services/user_cs_crm_store.py、user_cs_delivery_signoff.py | CRM、发票、签收业务事实（非缓存） | crm.db / signoffs.db 保留原始证据；核对 CRM/pipeline 与正式服务的唯一写者及记录 ID 后迁移 |
| app/infrastructure/billing/model_usage.py | 计费及钱包相关账本 | 不可当缓存删除；需核对与平台财务/结算账本的一致性与唯一结算权 |
| app/application/agent_tool_registry_store.py、app/security/license_store.py | 工具注册、许可与权限事实 | 不可当缓存删除；核对身份/权限权威边界及恢复策略 |
| app/db/xcmax_sync.py | 同步变更、outbox/inbox/游标技术账本 | 保留必要的离线传输记录；不得据此直接替代领域业务写入；未投递数据不可丢失 |
| app/infrastructure/workflow/checkpoint_bridge.py、app/neuro_bus/storage/sqlite.py、app/domain/autonomy/audit_log.py、app/application/network_stability.py、app/infrastructure/im/openim.py、app/application/proactive/service.py | 执行恢复、事件/审计、外部效果及消息投递账本 | 保留恢复、审计和幂等所需记录；核对与权威任务结果、审计或消息的关系，不另设权威任务状态 |
| app/application/shipment_excel_elt_fingerprint_store.py、app/application/shipment_elt/fingerprints.py | 导入幂等事实 | 主库唯一键是正常运行写入目标；禁止主库失败后自动转写侧库；历史 SQLite/JSON 保全，明确 legacy 配置及 JSON 兼容仍待核对迁移 |
| app/infrastructure/persistence/{sqlite_vector_store,user_memory_vector_store}.py、app/infrastructure/rag/dataset_vector_sqlite.py、app/infrastructure/mods/index_service.py | 向量与 Mod 索引 | 核实原始记忆/知识文档/商品目录来源、索引可重建性；不能先假定全部可删 |
| app/domain/app_pure/dataset_rag_queue.py、app/application/dataset_rag/store_identity.py | 并发锁及初始化技术存储 | 保留必要互斥，不能作为第二知识源 |
| packages/retort_engine/retort_engine/{history,core}.py | 引擎历史/执行记录 | 核对是否重复权威任务结果；仅保留必要引擎内部记录 |
| app/desktop_runtime/{db,migrate,database_generation_registry}.py、app/domain/shared_services/database_service.py | 备份、迁移和文件代际控制 | 保留恢复能力，历史副本不得变成生产写入目标 |
| app/utils/path_io/external_sqlite.py 的 sqlite_conn；文件分析、购买单位导入、考勤兼容读取 | 外部/历史源读取 | URI mode=ro + query_only，不创建缺失数据库、不允许写入；初始化写入改走现有 bootstrap 边界 |
| app/infrastructure/documents/shipment_workbook.py、app/legacy/routes/、app/application/elt/ | 旧业务查询及导入兼容 | 剩余直接 SQLite 访问待按业务合同、权限及实际部署核对 |
| scripts/、tools/、tests/、docs/evidence/ | 迁移/工具/测试/历史证据 | 与生产入口分开；迁移工具只有在明确授权、备份及对账时运行 |

## 本次代码边界

- 外部只读连接与内部已有 vector/index 连接、schema bootstrap 分离，不创建新的运行时或业务数据库。
- ORM 指纹查询故障向上传递，不伪装成不存在；正常模式记录失败不写历史 SQLite；历史查询和删除不创建新文件。显式 legacy 模式仍保留兼容，历史 JSON 仍有读取路径，不计为彻底收敛。
- 源码分类不等于安装目录实物清点。未获得授权的真实部署数据库清单及只读独立对账，不能清退任何真实数据。旧库切换须满足逐表/租户/实体 ID/金额与数量对账、待投递与幂等状态保全、原库备份与恢复测试，验证 SQLite/PG 同契约。

## 验收

新增 test_sqlite_storage_ownership.py 覆盖外部 URI 特殊字符、读写拒绝、缺失文件不创建、内部索引写入不受影响、主库写失败不回落、历史记录读取以及删除不新建文件。测试文件不是运行回执；合入或发布前须按真实运行结果登记。未获得全仓源码穷举及正式部署核对证据，本项保持部分。
