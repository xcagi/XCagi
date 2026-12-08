# Mod SSOT（唯一编辑源）

`xc/mods/` 是全部 Mod 的唯一编辑源（SSOT）。前端构建统一只读本目录，
旧平铺安装布局 `xc/XCAGI/mods/` 按需单向生成考勤和客来来包。宿主和桌面打包直接读取编辑源。

```bash
# 全量同步 SSOT → XCAGI/mods（改 Mod 后执行）
python xc/scripts/dev/mods_ssot.py sync

# 检查漂移（CI / 发版前）
python xc/scripts/dev/mods_ssot.py check
```

历史双副本 `mods-admin-runtime/` 已移除，冲突渠道 `sync-admin-mod-runtime.sh` /
`sync-enterprise-mod-seeds.sh` 已删除，统一由 `mods_ssot.py` 派发。

## 产品分类（根宪章 P008）

业务 Mod 只分基础、系统、行业、定制四类：基础 Mod 提供表格、文档、打印、数据转换等可复用能力；系统 Mod 提供 ERP、考勤等跨行业业务系统；行业 Mod 提供行业专属模块与通用模块组合；定制 Mod 提供特定客户专属模块与规则。四类共用原框架和模块实现，按原权限及合同交付。宿主核心、员工包、技术桥接与目录结构不是额外的业务 Mod 类型。市场一级分类仍仅模块、员工。

## 现有物理目录分层（兼容布局）

下表记录现存源码布局，不代表产品分类。`attendance-industry` 按职责属于系统 Mod；`industry/` 下客户专属包按定制 Mod 治理。迁移须保留 manifest ID、依赖、历史订单、数据和授权，先迁移调用方并回归，禁止只为改目录而重建运行时。

编辑源按用途分层组织（Mod id 仍是目录名，运行时导出到 `XCAGI/mods/<id>` 保持平铺）：

| 目录 | 层 | 成员 |
|---|---|---|
| `industry/` | 行业包（manifest 含 `industry` 块）与客户定制 | `accessories-packaging-industry`、`coating-industry`、`sz-qsm-pro`、`taiyangniao-pro`、`sunbird-attendance-custom` |
| `bridge/` | 宿主能力桥接（见 `app/mod_sdk/host_profile_defaults.py`） | 9 个 `xcagi-*-bridge` |
| `employees/` | 员工房子（承载工作流员工） | `xcagi-core-workflow-employees`、`lan-gate-ai-employee` |
| `tools/` | 工具 Mod | `kellai`、`xcagi-planner-excel-tools` |
| `_employees/` | 员工家具（employee pack，非 Mod） | 各员工包 |

发现逻辑同时兼容平铺（旧安装目录 / `XCAGI/mods/`）与分层两种布局；新增 Mod 请放入对应层。

### OA 办公自动化（`xcagi-oa`）

OA 是跨行业可选系统 Mod。企业在兼容 `host:oa-workspace ==1` 的宿主上授权并安装签名包后，从「OA 办公自动化」进入工作台。首次使用时，由有权管理本企业流程的账号在「发起申请」中选择事项、展开「配置审批流程」并指派一名本企业有效用户。停用流程后可建立替代流程，原申请及审批记录继续保留。

员工可提交请假、出差、人民币费用报销或用印申请，在「我的申请」按原单号查看进度，或在流程允许时撤回。指定审批人在「待我审批」查看业务字段、通过或填写原因驳回，在「我已审批」查询记录。申请、状态和审批意见使用宿主审批账本。报销的付款、请假的考勤登记及印章的实际使用各自独立办理。
