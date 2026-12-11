# Android PPT 生成员真机复验（#2585）

## 适用范围

原 #2586/#2597 已修复聊天失效提示和恢复入口。本候选仅补充可选择开启的诊断日志和真机采集器，不改变授权、会话代际、网络路由、消息提交、原回执恢复或执行规则。未连接 Android 真机，不能宣称现场故障已修复。原 #2585 当前已关闭，不将关闭状态视为真机验收。

## 复验准备

1. 在本候选提交上使用项目已有签名/构建流程制作测试 APK，并追加 Flutter 构建参数 `--dart-define=XCAGI_MOBILE_CHAT_DIAG=true`。默认构建关闭诊断。保持正常生产安全限制；不要修改设备配对、权限或网络安全规则。
2. 安装到已授权测试手机（避免覆盖未经备份的正式数据）。正常打开企业版应用并使用专用测试账号登录，USB 调试已授权，PC 已安装 Python 3.9+ 与 Android platform-tools。
3. 在仓库根目录执行：
   
   ```sh
   python3 xc/scripts/dev/android_ppt_chat_recheck.py --self-test
   adb devices
   python3 xc/scripts/dev/android_ppt_chat_recheck.py --build-sha "$(git rev-parse HEAD)" --out ./android-ppt-chat-recheck.json
   ```

   多设备时添加 `--serial`，模拟器启发式识别失败即拒绝。build SHA 为操作者声明，不是实际安装制品或服务端 SHA 证明；请另外核对原正式制品与部署记录。采集前保持手机 App 已启动。

## 现场操作与判据

跟随脚本逐步人工操作：登录与列表、打开 PPT 生成员、单次普通对话、单次无敏感内容 PPT 任务、前后台切换、Wi-Fi/移动网络切换、失效后从列表恢复。禁止自动重发旧任务；若有未知结果先核对原服务端回执。每一步手动输入 p/f/b，仅记录观察结果。

| 观察 | 初步排查方向 |
| --- | --- |
| scope_changed，route=true、identity=false | LAN/cloud 模式变化；若同代紧邻 revoked_scope，检查自动探测与身份隔离边界 |
| scope_changed，identity=true | 账号类型、企业或租户变化；确认其合法性，保留真实隔离 |
| scope_changed，endpoint=true | 后端连接地址变化；核对实际部署和配对 |
| revoked_401 / revoked_403 | 分别核对登录凭据状态 / 员工授权，不放松检查 |
| send_start 后无 first_token 或 reply_returned | 核查传输、首 Token、模型与执行端；无日志不代表未请求 |
| receipt_pending / transport_offline | 只核对原任务回执，不能据此认定未执行或重发 |
| reply_returned | 客户端调用返回，不能替代原任务最终回执和 PPT 文件验收 |

## 数据与证据边界

采集器仅保留固定事件字段、布尔值、整数、设备型号/版本、操作者步骤结果，不保存原始日志、截图、消息正文、令牌或连接地址。使用单一 App PID；进程退出、logcat 退出、超量或无诊断事件时结果为 inconclusive。模拟器判定是启发式，操作者仍须确认物理设备。退出码 0 仅表示采集流程完成且存在事件，不代表业务通过。JSON 报告默认本地 0600 权限新建；不自动上传。

现场验收必须独立关联原服务端回执、PPT 实际文件与部署版本，并检查同一任务未重复执行、真实权限撤销仍生效。工具本地 py_compile 与 10 项内置断言已验证；Flutter 构建、真机、生产路由根因仍待验。
