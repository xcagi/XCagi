# 管理端编制页旧外层组件

原位置为 `xc/admin-console/src/components/admin/XCmaxAdminDutyTab.vue`。原组件与内层运维组件分别读取同一编制，并用目录缺岗名单选择本地安装对象。编制图入口、目录登记和本地安装已迁入 `XCmaxAdminOpsTab.vue`，由原编制页签直接加载，统一读取宿主的逐员工编制结果。此处保留原文件全文供追溯。
