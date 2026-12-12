# 原生浏览器实际响应上限

`app/infrastructure/browser/runtime.py` 保留原 25 MiB 容量、身份/来源准入、写入尝试回执、导航及下载合同。原 `route.fetch()` 会先在驱动内完整解码主体；现在原请求门禁允许后继续同一浏览器请求，响应经 CDP Fetch/IO 顺序读取，最多读取 25 MiB + 1 字节，每块最多 64 KiB，主体缓冲最多 25 MiB，同时最多两份主体。超过限制关闭流并拒绝，不重复请求。已尝试的写入仍返回未知、要求核对、禁止重试。

Playwright 1.65.1 公共 CDPSession 不能寻址平面子会话，而弹窗首个请求在 Page 发布前就会发生。`target_session.py` 通过同一任务浏览器的额外回环 CDP 连接寻址官方平面会话；保留原 Playwright pipe 对浏览器的所有权。仅使用此浏览器报告的临时 profile/DevToolsActivePort，端口由浏览器随机分配并绑定 127.0.0.1，不使用任务输入的端点，不连接其他浏览器。连接不访问业务 HTTP、不导航、不重连或重放。关闭原隔离上下文后关闭连接。

Chrome 的控制 pipe 可能先于 `DevToolsActivePort` 文件发布就绪。初始化仅在原任务总截止时间内、有界等待最多 3 秒读取同一自有 profile 的文件；仅 `FileNotFoundError` 等待发布，权限错误和非法文件立即拒绝。验证后的原回环连接仍只建立一次，页面请求仍在原准入完成后发送。取消和原总截止时间会中止等待。

目标启动时先按协议顺序提交 Fetch 响应拦截与解除启动暂停命令，再允许原请求发送。配置的渲染器回执可能依赖首屏响应提交，因此不能让原请求门禁等待该回执；回执错误由同一失败通道接收。弹窗仍须满足原声明别名、唯一目标、原 context、已知 opener 和实际原请求绑定；未经声明或有歧义则拒绝。 对保留 opener、早于 Playwright 路由安装的首请求，CDP 在原生请求阶段暂停，并调用同一个原准入函数；不另建权限规则。原生目标 ID 与请求绑定，后续 Playwright Request 只能替换同目标、URL、方法一致的首请求描述。不同已声明别名可以访问相同 URL，单一别名不能复用其他目标。

使用仓内已锁定的 `websockets==16.1`（BSD-3-Clause）并明确列入 browser extra，避免自写 WebSocket 帧协议；其他包版本不变。CDP 收包上限 2 MiB、队列 16，不记录端点、响应正文、Cookie 或签名 URL。相关接口：[Target](https://chromedevtools.github.io/devtools-protocol/tot/Target/)、[Fetch](https://chromedevtools.github.io/devtools-protocol/tot/Fetch/)、[IO](https://chromedevtools.github.io/devtools-protocol/tot/IO/)。

## 同步 Computer Use 边界

实际消费者为 `application/computer_use.py` 的 `ComputerUseService._browser()` → `PlaywrightComputer`。它由原账号/租户、审批、请求指纹、原 run/step 回执和停止/撤权复核约束；来源仅取宿主 `XCAGI_COMPUTER_USE_ALLOWED_ORIGINS`。原计划最多 20 步、总截止 60 秒、单次预算最多 5 秒，不接收下载，使用独立临时上下文。其 `route.fetch(max_redirects=0,max_retries=0)` 仍会完整接收响应，原实现及模型均没有 25 MiB 容量合同。

因此本次只确认这个消费者、原容量缺口与同源原则，不把异步 Agent 的 25 MiB 自动套入同步入口，也不宣称该入口已获得传输内存上界。同步入口需要自己的明确容量合同及原生验收后再复用；原取消、迟到响应拒绝和重定向保护继续保留。
