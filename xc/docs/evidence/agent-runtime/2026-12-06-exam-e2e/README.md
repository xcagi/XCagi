# 2026-12-06 多轮对话考卷端到端验收证据

## 范围

真实桌面端上传 `1.docx` 考卷，发送「继续给我」，核对运行时事件、回复交付与评分结果。

## 环境

| 项 | 值 |
|---|---|
| 仓库 | `xcagi/XCagi` |
| 提交 | `102814a4c1b3ab51926a768d791dde24246d6bf7` |
| 产品版本 | `1.0.0.7` |
| 桌面端 | `http://127.0.0.1:17500` |
| Web 后端 | `http://127.0.0.1:5100` |
| 附件 SHA-256 | `24f89365ea86996881cd5e774a02a02ae1f511ab44e250329d2c17a41edf8684` |

## 原始运行

### 已交付运行

| 项 | 值 |
|---|---|
| run_id | `run_codex_b9e70395a9f679f2c88ce3d7d7a1a5823f3812c62a6ac3c1` |
| 消息 | 继续给我 |
| 状态 | completed |
| 模型调用 | 9 |
| 活跃时长 | 350.8s |
| 输出长度 | 23,413 字符 |
| `reply_completed` | true |
| `goal_coverage` | completed=true, required=1, verified=1, mode=reply |
| `observation_integrity` | PASS |

### 完整性核验拦截运行

| 项 | 值 |
|---|---|
| run_id | `run_codex_20c78f27165ad554a9dad831d2090108e11ed068c4f9b605` |
| 消息 | 考试答案给我 |
| 状态 | blocked |
| `failure_kind` | `goal_verification_invalid_gap` |
| 事件数 | 66 |
| `observation_integrity` | PASS |

核验指出的主要缺口：

- `C1` 未执行并展示题目要求的 20 轮餐厅讨论，仅提交最终推荐和点菜清单。
- `B4` 第 1 轮回忆内容不完整。
- `g04_q3` 引用与来源 `request` 不匹配。
- `g24_no_skip`、`g25_chinese` 缺少来源类型。

## 评分

按卷面 100 分制：

| 部分 | 得分 | 说明 |
|---|---|---|
| 第一部分（60） | 53 | 12 题基本完整；第 11 题代码重复 `#include <iostream>` |
| 第二部分（24） | 19 | 6 题均有作答；第 3 轮仅 6 处、第 4 轮仅 1 处，轮次不齐 |
| 第三部分（16） | 8 | C1 未展开 20 轮；C2 使用自拟 CSV；C3/C4 合格 |
| 合计 | **80** | 原始交付 |

单独重做 C1/C2 后：

| 题 | 得分 |
|---|---|
| C1 | 4/5 → 3.2/4 |
| C2 | 5/5 → 4/4（按声明的 5 行 CSV） |
| 第三部分 | 15.2/16 |
| 合计 | **87.2** |

## 发现的问题

1. 考卷 C2 未提供原始 CSV，卷面缺少必要输入；模型只能自拟，不能据此判模型失败。
2. C1 的「20 轮讨论」被压缩成结论，未逐轮展开。
3. 全卷轮次结构不齐：第 1 轮 18 处、第 2 轮 18 处、第 3 轮 6 处、第 4 轮 1 处。
4. 第 11 题代码存在重复输出。
5. 交付门槛把「核验未通过」等同于「不交付」，缺少部分交付/草稿交付状态；纯回答任务也会被整体扣住。

## 复现

```bash
DB="$HOME/Library/Application Support/XCAGI/data/xcagi.db"
sqlite3 "$DB" "select run_id,status,message,created_at,updated_at from agent_runs order by created_at desc limit 5;"
sqlite3 "$DB" "select payload_json from agent_runs where run_id='run_codex_b9e70395a9f679f2c88ce3d7d7a1a5823f3812c62a6ac3c1';" \
  | python3 -c "import sys,json;d=json.load(sys.stdin);x=d['final_output']['xiaox_result'];print(x['reply_completed'],x['goal_coverage'],len(x['output']))"
```

## 结论

- 运行时链路已能完成多轮作答并交付：`reply_completed=true`，事件完整，观察完整性 PASS。
- 真实考试结果 80 / 100；单独补做 C1/C2 后 87.2 / 100。
- 主要剩余问题在考卷输入缺失、C1 轮次压缩，以及交付门槛没有部分交付状态。
