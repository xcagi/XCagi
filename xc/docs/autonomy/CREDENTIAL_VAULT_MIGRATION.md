# 凭据统一托管 · 迁移手册（第一版）

> 用户 2026-10-19 批准的架构改造第三项。本手册只写步骤，**每一步改生产都要用户单独批准后才执行**。
> 全程不得在聊天、日志、工单、PR 或命令行参数里出现任何凭据值。

## 1. 代码里已经就绪的部分

| 位置 | 作用 |
| --- | --- |
| `成都修茈科技有限公司/MODstore_deploy/modstore_server/cred_vault.py` | MODstore（工单 + Para 派发）凭据层：`get_credential(name, task_id, purpose)`、审计、任务短期授权、日志脱敏 |
| `xc/scripts/autonomy/runtime_tools/credential_vault.mjs` | Mac 执行端（Para 代理 / Codex 包装）同等能力 |
| `xc/scripts/security/check_plaintext_credentials.py` | CI `gitleaks / credential-guard`：拦新增明文凭据，只输出 文件:行号:规则 |

后端顺序（MODstore 用 `MODSTORE_CREDENTIAL_*`，Mac 用 `XCMAX_CREDENTIAL_*`）：

- `*_CREDENTIAL_BACKENDS`：逗号分隔，默认 `env`；配置了 `*_CREDENTIAL_FILE_DIR` 时默认 `file,env`。
- `file`：目录内一个凭据一个文件，文件名就是变量名，权限必须 `0600`（目录建议 `0700`），否则拒读。
- `vault` / `kms`：只预留接口，选用会明确报「尚未实现」，不会静默回退。

审计位置（只有 谁/何时/任务/用途/后端/结果，没有值）：

- MODstore：`$MODSTORE_CREDENTIAL_AUDIT_DIR`，未设时为 `$MODSTORE_RUNTIME_DIR/credential_audit/credential_access.jsonl`，超过 20MB 轮转一份。
- Mac：`$XCMAX_CREDENTIAL_AUDIT_LOG`，未设时为 `~/.xcmax/credential-audit.jsonl`（`0600`）。

短期授权：MODstore 每次派单签发授权（默认 1 小时，`MODSTORE_CREDENTIAL_GRANT_TTL_SECONDS` 可调，最长 24 小时），
作用域取 `MODSTORE_CREDENTIAL_GRANT_SCOPES`（默认 `OPENAI_API_KEY,CODEX_API_KEY`）。派单提示词末尾只附
`MODSTORE_CREDENTIAL_GRANT={grant_id, task_id, scopes, expires_at}`，不含值和签名。Mac 代理按派单中的父任务、子任务和尝试次数登记使用，执行结束后先持久化该次授权的释放回执，再上报终态。
`MODSTORE_CREDENTIAL_TASK_GRANTS=0` 可关闭签发。

## 2. 第一版做不到、需要后续的部分

- **修复执行的隔离边界（2026-11-21）**：`original_pr_repair` 保持暂停，已完成执行和匹配 PR 只读核对。`customer_feedback_repair` 新增固定的 `srt-0.0.83-header-only-platform-v1` 准入：非 root Ubuntu 22.04 原生 PID/mount/seccomp 隔离、批准的平台模型分配和独立发布任务全部满足后才允许执行。仅配置开关、环境白名单或管理员审批均不能替代这些运行检查；不满足时仍保留 `waiting_credential_isolation`。
- **仅请求头注入**：复用 SRT 0.0.83 官方 `SandboxManager` / `filterRequest`，每次任务一个控制进程。真实模型 key 捕获到控制闭包后删除环境变量；子进程仅持有随机占位符。仅向匹配的 HTTPS 主机、路径、方法和批准模型注入 Authorization，拒绝其它目标及透传认证头。禁用通用 mask，因为它会把提示词正文中的占位符替换为真实 key。CA 私钥目录不在任务读写根内，隔离后启动模型前强制核验不可读；原生 namespace 测试与真实 TLS 注入/拒绝测试分别覆盖执行和网络边界。
- **独立发布身份**：发布器要求受信 execute 任务的 GitHub artifact digest，并绑定同一 request、run、source SHA 和 candidate SHA；每次新写前重读管理端准入，未知回执仅核对。原 PR repair 没有接入这套专用协议，不能使用客户修复标志绕开暂停。
- 可信候选发布器使用仓库既有的 [Gitleaks 8.18.4（MIT）](https://github.com/gitleaks/gitleaks/releases/tag/v8.18.4)，发布前扫描 `base..candidate` 的全部新增提交、合并解冲突内容及提交消息。规则和空忽略表来自可信发布环境，不接受候选配置、忽略文件或 `gitleaks:allow` 注释；扫描器缺失、版本错误或扫描失败一律拒绝发布。扫描只识别已知秘密形态，不能替代上述隔离，也不能保证识别任意编码后的凭据。
- Para 云端不在本仓库，无法新增「凭授权换凭据」接口；授权目前只在 MODstore 与 Mac 代理两端校验和审计，签名供下一版兑换接口使用。
- `MODSTORE_CREDENTIAL_GRANT_SIGNING_KEY` 未配置时，签名用进程内随机钥，只在本进程内可校验。
- Mac 执行端按工具的模型环境白名单启动子进程。显式派单授权会进一步限定密钥范围，并核对原派单任务 ID 和有效期。代理在审计日志旁的 `.attempts` 目录登记领取记录，进程重启后重复派发同一次尝试仍会被拒绝。同父任务的其他子任务可以按自己的授权执行。显式撤销整个父任务时，代理在 `.revoked` 目录保留按父任务 ID 摘要命名的撤销标记。审计文件和两个目录需一并保留。
- 日志脱敏覆盖：消息文本；异常堆栈原文不改写。

### 客来来桌面绑定

新版首次读取已有绑定时，会把配对授权码和出站令牌迁入当前系统用户的凭据库，配置文件仅保留引用。迁移需要当前操作系统用户可以写入和读回原生凭据库。凭据库锁定时，客户端提示当前绑定不可用。解锁后可重新操作，既有备份中可能仍含迁移前的值。

发起调用时，客户端复核当前连接、账号和获准范围，并持久记录调用决定。断开入口先阻断后续本机调用，再删除托管凭据并回读确认。`cleanup_pending` 表示本机凭据删除尚待确认。服务端令牌的吊销状态需要从签发方核对。

## 3. 生产迁移步骤（待批准，按顺序）

### 3.1 先轮换已公开的凭据（仓库是公开的，删代码不等于失效）

见 PR 报告里的「需轮换」清单。每项：在源系统改密 → 写入新位置（3.2/3.3）→ 验证 → 再作废旧值。

### 3.2 MODstore 服务器（`modstore.env`、`mac-control.env`）

1. 建目录：`install -d -m 0700 -o <服务用户> /etc/xcmax/credentials/modstore`。
2. 逐个把 env 里的密钥迁成文件：变量名即文件名，`install -m 0600 -o <服务用户> /dev/stdin <目录>/<变量名>`，
   值从安全输入框/密码管理器粘贴，**不要**用 `echo 值 >`（会进 shell 历史）。
3. 在 env 里新增 `MODSTORE_CREDENTIAL_FILE_DIR=/etc/xcmax/credentials/modstore`、
   `MODSTORE_CREDENTIAL_BACKENDS=file,env`、`MODSTORE_CREDENTIAL_GRANT_SIGNING_KEY`（新随机值，同样放文件后端）。
4. 重启前先只读核对：按确切变量名检查文件存在、权限 `0600`，不打印内容。
5. 经用户批准重启 MODstore；看 `credential_access.jsonl` 出现 `outcome=hit backend=file`。
6. 稳定一个发布周期后，再经批准从 env 中删除已迁走的明文行（先备份 env，备份权限 `0600`）。
   注意 `modstore.env` 第 132 行有语法错误，迁移前先修。

### 3.3 Mac mini（Para 代理 / Codex）

1. `install -d -m 0700 ~/.xcmax/credentials`，把 `DEVFLEET_DEVICE_TOKEN`、`OPENAI_API_KEY` 等写成 `0600` 文件。
2. LaunchAgent 环境加 `XCMAX_CREDENTIAL_FILE_DIR=~/.xcmax/credentials`（绝对路径），删掉 plist 里的明文值。
3. 用 `install_para_e2e_agent.sh` 重装代理（已包含 `credential_vault.mjs`），确认审计文件有 `para_device_ws` 命中。
4. 核对一轮测试派单的 `child_env` 记录，确认 `task_id`、`grant_id`、`grant_status` 及 `mode=model_allowlist`。结束后核对该次释放回执，再次投递相同尝试应被拒绝。单独检查同父任务另一个有授权的子任务可以执行，以及显式撤销父任务后所有子任务都被拒绝。
5. `~/.codex/config.toml` 不放密钥；Codex 登录态或 API Key 只走作用域内变量。17632 端口旧进程不在本次范围。

### 3.4 测试账号

- SUNBIRD 验收脚本已改为读 `SUNBIRD_ACCOUNT_PASSWORD`；管理员测试账号读 `MODSTORE_ADMIN_PASSWORD`。
- 演示账号、试点商家、E2E 账号：轮换后写入 CI Secrets 与服务器文件后端，再删除仓库里的默认值（另开 PR）。
