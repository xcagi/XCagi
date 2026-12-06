# 数据库迁移指南

迁移链与操作入口见 [迁移注册表](../MIGRATION_REGISTRY.md)，实际版本以 `alembic/versions/` 为准。
新模型和字段须随改动提交经人工审查的 Alembic 迁移；SQLite 桌面首启与历史升级、PostgreSQL 的 schema 演进均走同一迁移链。禁止以 ORM `create_all` 后直接 stamp head 代替正式升级。启动时必须比较库内全部版本戳与打包迁移链全部 head。客户自管 PostgreSQL 的启动检查只读取该数据库版本，不使用本地 SQLite 的版本或备份；未到 head 时由客户确认并完成 PostgreSQL 备份后，执行正式 Alembic upgrade，再启动桌面。已发布未知单戳兼容恢复仍需历史版本映射和实库证据；禁止推断多戳并直接覆盖。
本地可运行 `python scripts/dev/check_schema_drift.py`；CI 的 Alembic 检查执行迁移及模型一致性校验。

回归：`pytest tests/test_desktop/test_startup_schema_migration.py tests/test_desktop/test_startup_schema_migration_real_db.py tests/test_db/test_upgraded_db_orm_only_columns.py`；PostgreSQL 使用现有 `scripts/dev/verify_pg_history_upgrade.py`（仅隔离空测试库，需按脚本限制配置）。测试与独立验收结果分别记录，不将脚本存在视为通过。
