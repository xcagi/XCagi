# XCAGI/mods

旧版平铺运行目录由 `python xc/scripts/dev/mods_ssot.py sync` 生成。考勤的编辑源在 [mods/system/attendance-industry](../../mods/system/attendance-industry)，客来来的编辑源在 [mods/tools/kellai](../../mods/tools/kellai)。四个拆分工作流员工的编辑源在 [mods/employees](../../mods/employees)。桌面打包、宿主和前端构建直接消费编辑源。用 `python xc/scripts/dev/mods_ssot.py check` 校验已生成的镜像。
