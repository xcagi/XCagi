# xcagi-core-workflow-employees

兼容单体 Mod。实际可用成员以 [manifest.json](manifest.json) 的 `workflow_employees`、已安装包及权限为准。

| id | 职责 |
|---|---|
| `label_print` | 标签与打印信号 |
| `shipment_mgmt` | 出货单及打印后审计 |
| `receipt_confirm` | 收货与对账反馈 |

历史单体及拆分员工声明见 [workflow_employee_catalog.json](../../../config/workflow_employee_catalog.json)。`wechat_msg` 有历史兼容 ID 和后端路由，但不在本包现行 manifest 声明中；兼容代码不授予权限。

源码即本目录；正式安装通过统一商店及既有授权机制。宿主事件链仍在宿主，状态或审计占位回执不表示业务完成。

- [验收步骤](docs/ACCEPTANCE.md)
- [历史打包决策](PACKAGE_DECISION.md)
