# XCAGI 日常入口（START HERE）

> **稳定版本**：产品版本与工具链映射见 [`VERSION.md`](../VERSION.md)（唯一数字来源；本页不写死数字）
> **公开文档站**：<https://docs.xiu-ci.com/>  
> 源码启动请参阅[快速开始](QUICK_START.md)，从 `xcagi/XCagi` 的 `xc/` 目录安装锁定依赖并启动独立测试实例。

本页是 **18 份可直接执行** 的文档索引；更全的分层见 [`DOCUMENTATION_MAP.md`](DOCUMENTATION_MAP.md)。

> **当前产品线口径**：`xc/` 是 **数字企业操作系统的桌面宿主主交付线**。官网源码在仓根 `成都修茈科技有限公司/`，统一商店实际服务及部署证据另按现行商店权威源核验，移动 AI 协同 App 的统一客户端在 `mobile-flutter-poc/`，个人版冻结。跨线规范见仓根 [`README.md`](../../README.md)。阶段推进使用 1.0-A/B/C/D，不 bump 产品版本。

### 登记索引

任何文档声称 SSOT（唯一真相源）必须在 [`SSOT_INDEX.md`](./SSOT_INDEX.md) 登记。冲突时以 SSOT_INDEX.md 为准。`scripts/dev/docs_ssot_lint.py` 会在 CI 中检测未登记或冲突的 SSOT 声明。

---

## 0. 环境变量（克隆后先做）

在 `xc/` 目录按运行场景复制配置示例。含密钥或令牌的 env 文件应保存在本地。

| 场景 | 复制命令 |
|------|----------|
| FHD Docker 全栈 | `cp .env.fhd-docker.example .env.fhd-docker` |
| Web / PostgreSQL | `cp .env.example .env` 并编辑 `DATABASE_URL`、`SECRET_KEY` |
| 前端 Vite 开发 | `cp frontend/.env.development.example frontend/.env.development` |
| 本地 MODstore 日更 | `cp XCAGI/.env.local-market.example XCAGI/.env.local-market` |
| 企业桌面 SQLite | `cp XCAGI/.env.enterprise-desktop.example XCAGI/.env.enterprise-desktop` |
| 公网市场联调 | `cp XCAGI/.env.online-market.example XCAGI/.env.online-market` |

---

## 1. 启动与验收（8 份）

| # | 文档 | 用途 |
|---|------|------|
| 1 | [`QUICK_START.md`](QUICK_START.md) | 5 分钟跑通宿主 + MOD |
| 2 | [`guides/快速启动说明.md`](guides/快速启动说明.md) | 桌面 / Docker 命令速查 |
| 3 | [`architecture/CUSTOMER_TICKET_BUS_SSOT.md`](architecture/CUSTOMER_TICKET_BUS_SSOT.md) | 原工单处理、结果回流与客户确认 |
| 4 | [`DELIVERABLE_PRODUCT.md`](DELIVERABLE_PRODUCT.md) | 交付物清单与验收 API |
| 5 | [`../VERSION.md`](../VERSION.md) | 当前产品版本与企业版交付边界 |
| 6 | [`desktop_platform_parity_ssot.md`](desktop_platform_parity_ssot.md) | 桌面 SQLite 交付 |
| 7 | [部署路径](architecture/DEPLOY_PATH_SSOT.md) | 桌面私有化与其他部署方式 |
| 8 | [`security/LOCAL_DATA_POLICY.md`](security/LOCAL_DATA_POLICY.md) | 客户升级 / 日志 / 回滚 |

从仓库根目录安装依赖，再按需要执行检查。

```bash
cd xc
uv sync --locked --python 3.12 --extra server-api --extra dev
uv run --no-sync python scripts/dev/docs_ssot_lint.py --strict
uv run --no-sync pytest -q tests
```

前端检查在 `xc/frontend/` 运行。安装依赖后可以分别运行 lint、严格构建和单元测试。浏览器端到端测试的服务与浏览器准备步骤见 [Playwright 指南](../frontend/e2e/README.md)。

```bash
npm ci
npm run lint
npm run build:strict
npm test
```

---

## 2. 架构与扩展（5 份）

| # | 文档 | 用途 |
|---|------|------|
| 9 | [`ARCHITECTURE.md`](ARCHITECTURE.md) | 系统架构与设计决策 |
| 10 | [`FEATURE_MAP.md`](FEATURE_MAP.md) | 功能边界与目录职责 |
| 11 | [`guides/MOD_AUTHORING_GUIDE.md`](guides/MOD_AUTHORING_GUIDE.md) | Mod 开发规范（`xc/mods/` 为唯一编辑源） |
| 12 | [`guides/PLATFORM_SHELL.md`](guides/PLATFORM_SHELL.md) | 宿主壳与 edition |
| 13 | [`MIGRATION_REGISTRY.md`](MIGRATION_REGISTRY.md) | 迁移与入口统一登记 |

---

## 3. 工程与质量（5 份）

| # | 文档 | 用途 |
|---|------|------|
| 14 | [`TECH_STACK.md`](TECH_STACK.md) | 技术栈摘要 |
| 15 | [`guides/DEPENDENCY_LOCKS.md`](guides/DEPENDENCY_LOCKS.md) | uv / pip 锁定与 CI 安装 |
| 16 | [`guides/ALEMBIC_MIGRATION_GUIDE.md`](guides/ALEMBIC_MIGRATION_GUIDE.md) | 数据库迁移 |
| 17 | [`reports/COVERAGE_RAMP.md`](reports/COVERAGE_RAMP.md) | 覆盖率目标与补测清单 |
| 18 | [`MIGRATION_v2_DROP_PLAN.md`](MIGRATION_v2_DROP_PLAN.md) | `*_v2` 应用服务收敛策略 |

---

## 查看 CI 运行回执

在 GitHub Actions 中打开 [XCagi engineering checks](../../.github/workflows/engineering-checks.yml)，选择对应 PR 或主干提交的运行，核对检出 SHA 与各步骤结论。在该次运行的 Artifacts 区域可以下载已上传的回执，例如 `business-contract-evidence`，以及名称包含提交 SHA 的工作簿和 Redis 测试回执。触发条件和证据范围见 [CI 规范](../../docs/CI_SSOT.md)。

在 `xc/` 生成本地后端覆盖率报告：

```bash
uv run --no-sync pytest tests/ --cov=app --cov-report=html --cov-report=xml
```

用浏览器打开生成的 `htmlcov/index.html`。

**声称 vs 实测**：[CLAIMED_VS_ACTUAL.md](CLAIMED_VS_ACTUAL.md) · **测试索引**：[`tests/INDEX.md`](../tests/INDEX.md)

### 技术债全量门禁（Phase 12 · 发版前）

在 `xc/` 根目录执行（Python ≥3.11；前端需 `npm ci`）：

```bash
python3 scripts/dev/verify_version_anchors.py
python3 scripts/dev/count_raw_sql.py --max-fstring-sql 0 --max-text-f 0
python3 scripts/dev/count_type_debt.py --max-any 0 --max-type-ignore 0 --max-ts-nocheck 0
ruff check app/ && python3 -m mypy app/ --no-error-summary
python3 -m pytest tests/ --cov=app --cov-fail-under=35 -q
cd frontend && npm run lint && npm run type-check && npm run type-check:build && npm test
```

**稳定版验证**：按 [桌面双端平级 SSOT](desktop_platform_parity_ssot.md) 固定同一主线 SHA；完整 CI、双端安装和真实业务证据齐全后再发布。

---

## 4. 生产服务器部署（FHD API · 双模：tarball + compose）

> v10 线内迭代；详见仓根 [`docs/CI_SSOT.md`](../../docs/CI_SSOT.md)（Phase 1 tarball + Phase 2 compose runbook）。
> 当前发布优先级：先保证企业桌面端可交付，再打通 AI 员工商店授权 / 下载，最后收口移动 AI 协同 App。

| 步骤 | 命令（`xc/` 根目录） |
|------|------------------------|
| 锚点校验 | `python3 scripts/dev/verify_version_anchors.py` |
| 打包 | `bash scripts/deploy/fhd-pack-release.sh` |
| 发布到 update 站 | `bash scripts/deploy/fhd-push-release.sh` |
| 安装/切换 cron | 服务器：`bash /opt/fhd-full/scripts/deploy/fhd-install-server-cron.sh` |

- **默认模式**：`deploy_mode: tarball` → systemd `fhd-full.service`，端口 `5100`
- **compose 模式**：manifest `deploy_mode: image` → `fhd-apply-release-compose.sh` + `ops/docker/docker-compose.fhd-prod.yml`（digest 钉扎，GHCR 拉取）
- **可选覆盖**：服务器 cron 环境设 `FHD_DEPLOY_MODE=image|tarball` 可覆盖 manifest（见 `fhd-auto-update.sh`）
- **manifest**：`/var/www/update/releases/stable/server/fhd-manifest.json`（v2 含 `image` / `image_digest`）
- **约定**：生产机 **不 git pull、不手改** 业务代码；失败自动回滚：

```bash
# tarball
FHD_RELEASE_TARBALL=/opt/fhd-full/.deploy-last.tar.gz \
  bash /opt/fhd-full/scripts/deploy/fhd-apply-release.sh

# compose（digest 见 manifest）
FHD_API_IMAGE=ghcr.io/42433422/XCMAX/xcagi-fhd-api \
FHD_API_IMAGE_DIGEST=sha256:... \
  bash /opt/fhd-full/scripts/deploy/fhd-apply-release-compose.sh
```

- **健康检查**：`curl -sf http://127.0.0.1:5100/api/health`
- **冻结错误制品**：`mv .../fhd-manifest.json{,.hold}`

---

## 相关链接

- 仓根地图：[`README.md`](../../README.md)
- **发布验收**：[Windows](WINDOWS_RELEASE_SSOT.md)、[macOS](MACOS_RELEASE_SSOT.md) 与 [客服工单闭环](architecture/CUSTOMER_TICKET_BUS_SSOT.md)。
- **国际化**：[`docs/I18N_ROLLOUT.md`](I18N_ROLLOUT.md) · 前端 `src/i18n/`（zh-CN / en-US）；`localStorage.xcagi_locale` 切换
- CI 规范：[`docs/CI_SSOT.md`](../../docs/CI_SSOT.md)
- OpenAPI：启动后 `http://127.0.0.1:5000/docs`
- Android **实验骨架·非签约级**：`guides/MOBILE_ANDROID.md` · 与 [`VERSION.md`](../VERSION.md) 对齐
