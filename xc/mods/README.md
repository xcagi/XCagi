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

## 源码目录

业务 Mod 的基础、系统、行业、定制分类分别使用 `foundation/`、`system/`、`industry/`、`custom/`。目前完成定类的系统包和客户包已经迁入对应目录，manifest ID 用于依赖、商品及授权关联。编辑源通过 `mods_ssot.py` 检查唯一 ID，旧安装导出使用 `XCAGI/mods/<id>`。

| 目录 | 职责 | 成员 |
|---|---|---|
| `system/` | 跨行业业务系统 | `attendance-industry` 和 13 个 `xcagi-*` 系统包 |
| `industry/` | 行业业务包 | 62 个行业模块 |
| `custom/` | 客户专属模块 | `sz-qsm-pro`、`taiyangniao-pro`、`sunbird-attendance-custom` |
| `bridge/` | 宿主能力桥接 | 按现有宿主 profile 管理 |
| `employees/` | 工作流员工模块 | `xcagi-core-workflow-employees`、`lan-gate-ai-employee` 等 |
| `tools/` | 独立工具 | `kellai`、`xcagi-planner-excel-tools` |
| `_employees/` | 员工包 | 各独立 employee pack |

源码定位、签名构建、桌面暂存和市场发布共用分层目录清单。历史平铺安装通过既有安装路径读取。

### OA 办公自动化（`xcagi-oa`）

OA 是跨行业可选系统 Mod。企业在兼容 `host:oa-workspace ==1` 的宿主上授权并安装签名包后，从「OA 办公自动化」进入工作台。首次使用时，由有权管理本企业流程的账号在「发起申请」中选择事项、展开「配置审批流程」并指派一名本企业有效用户。停用流程后可建立替代流程，原申请及审批记录继续保留。

员工可提交请假、出差、人民币费用报销或用印申请，在「我的申请」按原单号查看进度，或在流程允许时撤回。指定审批人在「待我审批」查看业务字段、通过或填写原因驳回，在「我已审批」查询记录。申请、状态和审批意见使用宿主审批账本。报销的付款、请假的考勤登记及印章的实际使用各自独立办理。
