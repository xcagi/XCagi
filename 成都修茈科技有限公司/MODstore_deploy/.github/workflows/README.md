# MODstore GitHub Actions

XCagi 的 GitHub Actions 从仓根 `.github/workflows/` 运行。以下三个文件作为编辑源，由 `xc/scripts/dev/publish_ci_workflows_to_root.py` 生成对应根工作流。

| 当前编辑源 | 当前根工作流 |
| --- | --- |
| `ci-backend-python.yml` | [`modstore-ci-backend-python.yml`](../../../../.github/workflows/modstore-ci-backend-python.yml) |
| `prod-deploy.yml` | [`modstore-prod-deploy.yml`](../../../../.github/workflows/modstore-prod-deploy.yml) |
| `prod-deploy-receipt.yml` | [`modstore-prod-deploy-receipt.yml`](../../../../.github/workflows/modstore-prod-deploy-receipt.yml) |

在仓根运行 `python xc/scripts/dev/publish_ci_workflows_to_root.py --apply` 生成这三份投影，运行 `python xc/scripts/dev/publish_ci_workflows_to_root.py --check` 检查源与投影一致性。其余本目录文件保留历史溯源。

官网发布入口由根工作流 [`corp-site-deploy.yml`](../../../../.github/workflows/corp-site-deploy.yml) 直接维护。它沿用 `XCMAX_AUTO_SITE_DEPLOY` 和 `XCMAX_REMOTE_ROOT` 等已有部署配置。`/root/XCMAX`、`/root/modstore-git` 是原服务器检出目录的查找候选，仓内产品源码位于 `xc/`。
