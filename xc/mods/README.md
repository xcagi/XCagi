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

## 目录分层

编辑源按用途分层组织（Mod id 仍是目录名，运行时导出到 `XCAGI/mods/<id>` 保持平铺）：

| 目录 | 层 | 成员 |
|---|---|---|
| `industry/` | 行业包（manifest 含 `industry` 块）与客户定制 | `accessories-packaging-industry`、`coating-industry`、`sz-qsm-pro`、`taiyangniao-pro`、`sunbird-attendance-custom` |
| `bridge/` | 宿主能力桥接（见 `app/mod_sdk/host_profile_defaults.py`） | 9 个 `xcagi-*-bridge` |
| `employees/` | 员工房子（承载工作流员工） | `xcagi-core-workflow-employees`、`lan-gate-ai-employee` |
| `tools/` | 工具 Mod | `kellai`、`xcagi-planner-excel-tools` |
| `_employees/` | 员工家具（employee pack，非 Mod） | 各员工包 |

发现逻辑同时兼容平铺（旧安装目录 / `XCAGI/mods/`）与分层两种布局；新增 Mod 请放入对应层。
