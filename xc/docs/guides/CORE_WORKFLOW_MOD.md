# 核心工作流 Mod

现行工作流员工目录：[workflow_employee_catalog.json](../../config/workflow_employee_catalog.json)。实际可用成员取决于安装和授权，历史单体员工 ID 不等于已安装。

兼容单体包：[源码说明](../../mods/employees/xcagi-core-workflow-employees/README.md)、[manifest](../../mods/employees/xcagi-core-workflow-employees/manifest.json)。现行 manifest 声明 `label_print`、`shipment_mgmt`、`receipt_confirm` 三名员工；微信与电话员工按目录中的拆分 Mod 声明及实际安装状态核对。

- 源码位于 `xc/mods/employees/xcagi-core-workflow-employees/`。客户通过统一商店及正式安装机制取得获授权制品。
- `GET /api/mod/xcagi-core-workflow-employees/status` 与 `POST /api/mod/xcagi-core-workflow-employees/employees/{employee_id}/run` 按实际安装包和权限核验。
- [包内验收](../../mods/employees/xcagi-core-workflow-employees/docs/ACCEPTANCE.md)；状态回执不替代真实业务结果。
