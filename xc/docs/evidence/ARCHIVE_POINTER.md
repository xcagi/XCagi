# 历史验收原件归档指针

2026-10-25 的两轮历史媒体清退保留了原始清单。以下路径、批次及统计为历史记录，不代表新仓已取得原件或完成独立归档验收。

| 批次 | 历史位置 | 本仓原清单 |
|---|---|---|
| evidence-bulk-20261025 | `~/XCMAX-archives/evidence-bulk-20261025/` | [JSON](archives/evidence-bulk-20261025/MANIFEST.json) / [TXT](archives/evidence-bulk-20261025/MANIFEST.txt) |
| evidence-bulk-20261025-round2 | `~/XCMAX-archives/evidence-bulk-20261025-round2/` | [JSON](archives/evidence-bulk-20261025-round2/MANIFEST.json) / [TXT](archives/evidence-bulk-20261025-round2/MANIFEST.txt) |

第二批历史报告记载移出 930 个媒体/二进制文件，约 394.62 MiB；两批清单可能重叠，不相加作为唯一原件数量。原路径和 XCMAX 名称只用于历史追溯，不是 XCagi 运行依赖。历史能力中心媒体曾通过 COS 预签名 URL 提供；预签名地址或清单存在均不代表当前可读。

## 归档与清退条件

- 独立核验人须从已授权的持久存储取回原字节，逐项核对原路径、大小及 SHA-256，并记录不可变对象标识、保留期、来源提交和取回回执；缺失、失权、损坏或不可读均不通过。
- 第一批 JSON 的 `files` 是路径映射（`size`、`sha256`）；第二批是数组（`path`、`bytes`、`sha256`）。清单只证明预期摘要，不证明原件存在或独立验收通过。
- 原日志、截图、视频及历史报告只在原件已独立校验、索引及真实消费者均已迁移后清退；不得为净删除指标损坏历史证据。客户数据、秘密及未脱敏原件不得上传公开仓库。
- 新证据按来源提交、任务/验收标识及摘要登记，原件写入受控存储；主干保留必要的脱敏索引、结果和回执。测试夹具与产品资源不属于无序日志或历史截图。

当前批次原件的外部持久存储及独立取回回执未核验，状态为待验；已迁入的原件暂不删除。安全扫描原件的受控保留另由 [#407](https://github.com/xcagi/XCagi/issues/407) 跟踪。

按实际 Git 树统计现有证据大小（不可用历史统计替代）：

```bash
git ls-tree -r -l HEAD -- xc/docs/evidence/ | awk '{s+=$4} END{printf "evidence MiB=%.2f\n", s/1024/1024}'
```
