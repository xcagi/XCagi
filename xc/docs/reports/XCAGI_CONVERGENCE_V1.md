# XCAGI 内部收敛施工回执 V1.0

核对基线为 `xcagi/XCagi@661e4d3d0e60f7cc687ce81e299f854286aa618c`，施工与测试记录见[集成 PR #6](https://github.com/xcagi/XCagi/pull/6)。路径未加前缀时相对于 `xc/`。合入状态和同次提交的 CI 以 PR 及其运行记录为准。表中的“已核验”限于写明的范围。构建制品以回执中的实际 checkout SHA 为准，PR 测试合并提交、分支头与合入 main 的提交分别核对。“部分”表示有代码或局部回归，仍缺该条终态证据。“待外部验收”要求绑定实际制品、运行环境和业务回执。

| 编号 | 施工项 | 状态 | 核对到的实现、改动和剩余条件 |
|---|---|---|---|
| 01 | 工程目录 | 已核验 | 最后一个根级产品包移到 `xc/packages/xcagi_common`。产品线校验、员工构建器、发布装包和测试改用产品树。仓库根保留宪章、工程文档及 Actions。 |
| 02 | CI | 部分 | 工程与变更日志在根 Actions 调度。产品门禁执行全部 32 个宿主域，并列出 2 个官网域。三端移动与 Windows 候选构建迁入根目录；旧 XCMAX 工作流发布器的重复契约已迁移到真实入口。 |
| 03 | 版本 | 已核验（源码锚点） | `VERSION.md` 驱动 Python、平台、前端、发布目录和容器标签。此次校正旧容器标签，工具链映射为 1.0.0，产品为 1.0.0.7。运行设备版号须独立读回。 |
| 04 | 配置 | 部分 | 本仓可核对授权契约、编制、设计 Token 及 CI 归属。跨仓账号联验可显式定位独立商店和官网，实测用历史权威提交 395bb8e 的 8 个原文件通过 21 项。其他部署版本的定价与文案须另行核对。 |
| 05 | 依赖 | 部分 | Python 从 `uv.lock` 安装，服务端锁更新器与检查器直指同一文件；前端从锁文件安装。GPU、全部平台安装与镜像启动未全验。 |
| 06 | Agent Runtime | 部分 | 聊天从 `application/agent_runtime/chat.py` 经网关和既有 dispatcher 入队。直接入口及动态插件仍需逐个核对。 |
| 07 | 编排 | 部分 | 业务工作流走现有 `agent_orchestrator`；网关对旧规划层的反向依赖已清退。还需覆盖所有通用入口。 |
| 08 | 模型循环 | 部分 | 小X transport 创建 CodexClient。专业模型调用与通用执行循环要按实际调用用途归类。 |
| 09 | 工作流 | 部分 | 原编排器将业务 DAG 交给 LangGraph；执行权限、幂等和提交归属原步骤执行服务。缺所有工作流的重启回放。 |
| 10 | 调度 | 部分 | 网关唤醒原 dispatcher；移除 NeuroBus 中无消费者的实验调度模块。后台触发源尚未全验。 |
| 11 | 工具目录 | 部分 | 宿主工具注册、持久化、v2 工具规范和显式空授权均已回归。动态安装的 MCP、HTTP、桌面及浏览器工具仍需逐类检查能力、权限及卸载撤权。 |
| 12 | 员工执行 | 部分 | 员工 Cron 走 `scheduler_canonical.submit_occurrence`；全岗位实际派工、交接、取消尚待同链验证。 |
| 13 | 旧执行器 | 部分 | 通用聊天模式策略迁入 `agent_runtime/chat.py`，删除旧 `planner_compat/offline.py`；兼容 JSON、SSE 和批量入口保留原只读适配行为。原模式与权限回归接入根 CI，待新提交实际运行结果。其他官方 Mod 及流式接口仍有 planner 兼容消费者，Rasa 健康检查仍读 `ai_engines`。 |
| 14 | 任务身份 | 部分 | SQL、内存、队列读取同一 task_id 规则，入队和重放可关联同一 run_id。跨所有外部工具的 step_id 回读未齐。 |
| 15 | SQL 账本 | 部分 | 已验证持久化、审批恢复及部分重复提交约束。需逐项证明旧执行账本没有权威写入者并核对存量数据。 |
| 16 | 生命周期 | 部分 | 状态图在 `domain/task_lifecycle/machine.py`，有生命周期和迁移回归。所有终端、回调的状态投影仍需核对。 |
| 17 | 审批 | 部分 | 原审批事务验证等待、拒绝、取消和重复批准；跨租户读写有负控。业务策略全量等价仍待核。 |
| 18 | 恢复 | 部分 | 遗失目标核验与清单核验的公共恢复逻辑归到既有 checkpoint 实现。观察租约过期后，旧 token 无法入队，同一原任务以新 token 重新核对。隔离 SQLite 实等 121 秒后观察到一次恢复入队。原任务、SQL 并发、实际升级和外部副作用需分别验收。 [#1202](https://github.com/xcagi/XCagi/pull/1202) |
| 19 | 结果核验 | 部分 | 销售隔离业务链检查订单、库存、金额、导出内容及重启读回。真实客户验收和各业务最终签收缺口保留。 |
| 20 | 后台调度 | 部分 | 员工 Cron 经既有执行链；正式 NeuroBus 保留事件投递，退役无消费者的内存编排原型。尚未证明所有订阅者共用一个执行入口。 |
| 21 | 生命身份 | 部分 | `LifeIdentity.bind` 和 workspace 持久状态保存原 life_id，实际 SQLite 热备份重新打开后身份保持，个人升企业及其成员读到同一 life_id。缺新旧安装包跨版本真机证据。 |
| 22 | 生命协调 | 部分 | 已有宿主偏好、生命周期与 NeuroLifeline 组件。完整休眠、重启、升级及原任务恢复尚未实体验收。 |
| 23 | 小X与小C | 部分 | 共享运行时和产品身份模型。官网咨询由平台管理员推进，小X派工给用户客服和生态伙伴。隔离环境沿原工单走通授权审批、客户领码、企业桌面核销及小C回读，宿主和市场回归共 21 项通过。生产接待待验。内部渠道到企业稳定渠道的原包升级未验。 [#1207](https://github.com/xcagi/XCagi/pull/1207) |
| 24 | 认知路由 | 部分 | `agent_runtime/task_complexity.py` 复用 cognitive router，NeuroBus 有意图接入，BERT/蒸馏推理按原顺序复用 30 个标签。两套 DeepSeek 意图入口复用提示词、槽位和凭据读取，原模型输入摘要一致；历史推断与普通消息缓存分离，混合规则的嵌套结果按次复制，采购单位按当前租户解析。不同入口、等级的选择一致性仍需复验。 |
| 25 | L1–L6 | 存在代码缺口 | 离线门禁按独立 HMAC、源码 SHA、原件及部署摘要验收。196 项门禁与 116 项宿主回归通过。报告缺少当前租户、life_id、部署有效期及撤销绑定，宿主 verified_autonomy_level 维持空值。合成签发测试不授予产品自治等级。 |
| 26 | 战略到任务 | 部分 | 季度计划持久化后，`enterprise_cognition/goals.py` 可按摘要和条目绑定目标，`execution.py` 给获准目标分配 task_id 并校验 run 和父子关系，outcomes 读回结果。已通过隔离回归，缺真实经营周期的完整回执。 |
| 27 | 记忆写入 | 部分 | Memory v2 HTTP 接入与用户记忆候选写入可定位。Persy、偏好、员工记忆的所有写者尚未穷举。 |
| 28 | 记忆检索 | 部分 | 用户记忆检索、关系检索与 Persy 有不同入口；有路由测试，尚缺逐场景权限及召回等价对照。 |
| 29 | 向量设施 | 部分 | 四处同款余弦评分合为一份，个人记忆与表格检索复用 SQLite 排序。向量索引后台和数据库方言未全验。 |
| 30 | 知识库 | 部分 | 混合检索、分块、SQLite 数据集索引与 Neuro 知识检索复用公共评分。API Key、反馈与未回答问题复用数据集的 JSON 原子写者，旧文件、PBKDF2 凭据与撤销行为已复验。工件隐式写者已退役，生产 Python 净减 296 行。旧顶层 `POST /api/knowledge/v1/ingest` 与 `POST /api/knowledge/v1/query` 均返回 404。数据集文档接口在进程重启后沿原审批写入一次，新旧文档均可读回。文档格式、后端切换和重建需继续验证。 [#1219](https://github.com/xcagi/XCagi/pull/1219) |
| 31 | 经验学习 | 部分 | 经验读回和 NeuroBus 回放已有消费者。缺实际任务结果写入后被后续真实任务使用的配对证据。 |
| 32 | 记忆权限 | 部分 | 员工记忆、用户检索后端、租户身份和 Mod 权益隔离均有已执行回归。同库同问题按租户独立计数。既有 500 条问题和 2,000 条反馈上限内只淘汰当前租户的旧记录。三进程共写的 36 条问题计数、18 条反馈及三把密钥的吊销均已回读，写入失败原文件保全。企业、部门、员工、用户与生命体五个层级之间的全部授权组合仍待验。 |
| 33 | 模型网关 | 部分 | 小X网关调用现有模型准入、资金预留与结算。实测网关失败及等待回执、计费迁移与重试。第三方专业模型入口和外部账单仍须核对。 |
| 34 | 动态选模 | 部分 | 同一次路线选择复用企业配置快照，检查模型偏好与动态发现；模型能力、成本与实际模型回执仍需端到端核对。 |
| 35 | 预算 | 部分 | 原有任务成本、运行预留、并行预算准入和模型结算已有回归。对企业、员工、任务的真实扣款、退款及跨账对账仍需有效经营记录。 |
| 36 | 账号身份 | 部分 | 已核宿主账号契约、移动租户绑定和主体投影。各终端同一账号的实际登录、撤权、刷新未齐。 |
| 37 | 权限 | 部分 | 移动同步使用当前会籍、审批角色、发货权限与租户核实数据；无归属的旧记录留给有权限的管理入口。两租户通过 HTTP 和真实 SQLite 验证，其他渠道的权限边界仍待核。 |
| 38 | 计费权益 | 部分 | 模型用量账、钱包、预留及结算各有代码；软件、会员、消费、Mod 四类账须与市场实账核对。 |
| 39 | 凭据 | 部分 | 模型凭据解析按配置来源工作。渠道与设备授权需全域撤权、轮换、重启验收。 |
| 40 | 数据库访问 | 部分 | 同步原始收件箱区分真实 IM 业务回执和待复核冲突，八个失效写者与两层管理转发已删除。启动时直接调用现有历史分库保护，清退原 SQLite/PG 分库空壳与旧部署镜像脚本；保护保留原文件与历史数据。其余独立连接和跨业务事务未全验。 |
| 41 | 权威写者 | 部分 | 模型用量具有唯一键，记忆候选有修订语义。跨 Mod、ERP 和外接业务系统的写者未完整列齐。 |
| 42 | Alembic | 部分 | 空 SQLite 库执行完整 upgrade head 并与宿主 metadata 比对通过。另在 PostgreSQL 16.2 上从历史基线升级：6 类业务记录保全，重复升级无变化，漂移负控被识别。SQLite 对两个表达式索引反射有限。仍缺客户原历史库。 |
| 43 | 文件 | 部分 | 授权路径、创建修改删除及回执有回归。上传、知识、桌面和导出的文件身份及权限映射未全验。 |
| 44 | NeuroBus | 部分 | 可靠投递与持久回执已测；退役无消费者的实验执行逻辑。根 CI 接管原 12 个真实 Redis 测试文件，保留原零跳过约束与提交回执。独立 Redis 6.2.14 上 245 项全部通过。需核对其他发布器与全部外部订阅者。 |
| 45 | 缓存 | 部分 | 本地查询缓存按单项 TTL 过期，Redis 查询沿共享后端。已在独立 Redis 上跨进程写入、读回，并验证 TTL 到期后读取为空。其他缓存域、多节点故障及回切仍待验。 |
| 46 | 日志错误 | 部分 | 管理 API、脚本和测试直达原自治审计写者，删除应用层转发。跨端错误码和链路关联未验全。 |
| 47 | Mod SDK | 部分 | 从分层行业模板创建新包，经测试签名、宿主校验和安装回读。真实 HTTP 覆盖上一签名版本回滚、重启生效、卸载后同 ID 重装和旧路由移除。多 worker 同步撤销与客户现场矩阵待验。 |
| 48 | 员工规范 | 部分 | 宿主现有员工包和治理包复用编制；四个投影从同一编制生成，13 个员工构建器逐包比对归档。管理端名册由 55 岗收敛至 12 名正式员工，43 个旧岗位的职责按技能承接。商店正式签名及上架待验。岗位全生命周期未验。 [#1160](https://github.com/xcagi/XCagi/pull/1160)、[#1164](https://github.com/xcagi/XCagi/pull/1164) |
| 49 | Mod 目录 | 部分 | 考勤和客来来迁至权威 Mod 源，删除旧安装镜像中的 27 个重复文件。企业打包逐字比对 14 个 Mod，按需生成旧式安装布局后，16 项 SQLite 读写、HTTP 和历史数据升级回归通过。客服页与物理视图现共用 Mod 目录定位，两组原仓回归 26 项通过。其余商品和管理端扩展尚需按项核实。 [#1192](https://github.com/xcagi/XCagi/pull/1192) |
| 50 | 商店 | 部分 | 宿主回执与固定版本的商店 FastAPI、SQLite 工单联测，覆盖服务端已提交但响应丢失、同一回执重放、安装登记与运行核验。员工包安装在归属写入并读回后才确认成功，同包重试保留原安装收据。宿主目录、上传及移动入口在隔离环境通过 27 项回归。生产支付、退款、撤权及跨系统实账对账待验。 [#1204](https://github.com/xcagi/XCagi/pull/1204) |
| 51 | 可选 ERP | 已核验（宿主启动与准入） | 从源码移除产品、管理端和旧安装布局三处 Mod 目录，用独立环境启动 `run:app`。两个运行目录没有 manifest，ping、健康和 OpenAPI 均返回 HTTP 200，产品版本为 1.0.0.7。此项使用被动宿主，第三方 ERP 对接与实际营业另验。 |
| 52 | API | 部分 | 多个移动任务端点复用桌面处理器；移动员工名录已改用宿主现有名录服务，保留移动返回格式，验证租户、管理身份和安装状态。2026-12-07 22:38（北京时间）生产看板的 9 个断点和 37 个目标逐项匹配 GitHub，浏览器读回首页和两张清单。此前曾有 503 和超时，发布身份仍待核对。其余业务 API 仍需全量核对。 [生产回执](https://github.com/xcagi/XCagi/issues/1176#issuecomment-7485522401) |
| 53 | 宿主管理端 | 部分 | FHD 管理端可直接从本仓生成生产 Web 包并通过静态路由检查。实际设备、审批和结果回读未全验。 |
| 54 | 前端状态 | 部分 | 移动同步游标绑定租户和账号，ACK 只确认服务端已向该账号交付的范围。旧 Flutter 本地游标可从本人的首批记录继续。其他终端的离线写入、撤权与缓存失效仍待核。 |
| 55 | 多端协议 | 部分 | Android、iOS、HarmonyOS 共用 Flutter 业务源码。三端原生候选构建已接入根 CI，Linux 和 macOS 各执行全套 Flutter 测试。真机安装、同账号切换和升级后的行为另验。 |
| 56 | 设计系统 | 部分 | 宿主与 Flutter 的 Token 生成及静态对比可运行，企业端、管理端与太阳鸟可构建。移动工作台、设备状态与错误提示复用共享组件和设计令牌。Flutter 814 项通过，1 项原有测试跳过，Android、iOS 和鸿蒙真机待验。全终端组件交互和可访问性仍需实测。 [#1194](https://github.com/xcagi/XCagi/pull/1194) |
| 57 | 清退 | 部分 | 已删除 27 个重复 Mod 文件、8 类失效同步写者、两层冲突服务、会话与市场账号转发、数据库初始化空壳和 4 个总线原型。保留有官方 Mod、历史安装或外部调用契约的入口。 |
| 58 | 大文件 | 部分 | 原重复核验恢复主体已去重。其他大文件需按职责和行为测试拆分，尚无全仓完成证据。 |
| 59 | 全链路回归 | 部分 | 已运行登记的 35 个业务场景（33 个 pytest 节点，参数展开 37 个测试），含真实数据库、XLSX、权限与进程重启。用例使用合成经营数据。本机 LibreOffice 开发版本在原 2 GiB 配额内打开一项工作簿失败，变更前后均可复现；根 CI 已接入真实 Calc，逐项核验原文件摘要、Data!C2 和获批写入次数。 |
| 60 | 发布 | 待外部验收 | 候选构建、制品摘要与正式发布各自登记。官网更新器待后端同步与必要服务重启核实后再推进版本回执，失败可重试同一提交。隔离 Bash 回归 26 项通过，未执行生产发布。当前仍需绑定同一 SHA 的设备验收、原版本升级恢复、真实模型和客户业务回执以及正式发布授权。 [#1205](https://github.com/xcagi/XCagi/pull/1205) |

## 从主干 44ce5e6 接续执行链收敛

[PR #7](https://github.com/xcagi/XCagi/pull/7) 已合入主干 `44ce5e6`。与合并前候选 `3b71b09` 的文件树相同，运行编号和历史任务编号均保留。合并前工程检查的数据库及恢复组 652 项通过，诊断及持久化组 2,598 项通过、6 项跳过，35 个登记业务场景对应的 37 个测试全部通过。合入后，主干的前端构建、权威源检查、运行时契约及 Windows 安装包复验全部通过。[候选工程检查](https://github.com/xcagi/XCagi/actions/runs/47530499788) · [候选 Windows 安装包](https://github.com/xcagi/XCagi/actions/runs/47530499767) · [主干工程复验](https://github.com/xcagi/XCagi/actions/runs/47531900820) · [主干 Windows 安装包复验](https://github.com/xcagi/XCagi/actions/runs/47531900374)

[PR #10](https://github.com/xcagi/XCagi/pull/10) 已合入主干 `5145df29`。该提交的本地任务、员工与审批回归共 474 项通过、17 项跳过。首次主干完整检查中，PostgreSQL、Redis、Calc、权威源及前端通过，执行与持久化组有 23 项失败、3,158 项通过、23 项跳过。失败集中在员工原文件读回与审批后的工作簿导入。[主干复验](https://github.com/xcagi/XCagi/actions/runs/47538710044)

| 调用路径 | 权威实现与历史合同 |
|---|---|
| 小X 网关首次准入、按请求键重试 | 任务仓储的 `create_task_run` 持久化原运行和执行队列。队列已有记录却没有原父任务时，保留旧回执供核对。 |
| 员工定时任务与工作线程 | `scheduler_canonical.submit_occurrence` 提交原任务。跨模块同步驱动与后台调度器均先领取该任务的执行权，再调用同一执行函数。 |
| 小X、通用 Agent 与工作流 | `agent_runtime` 把原请求绑定到小X；`agent_orchestrator` 持久化运行、计划、审批和执行权。执行 DAG 时，`workflow_runtime` 将原运行和步骤执行器交给 LangGraph。工作流定义、冻结节点和历史步骤表用于原编号的审计与恢复。 |
| Planner 桥与旧接口 | 已发布的 `mod_sdk/planner_compat.py` 保留聊天、批量、流式和工具协议。注册工具交给宿主现有工具准入；三个聊天入口调用同一应用实现。`legacy` 中的知识读写另归 P3，不能据目录名删除旧数据接口。 |
| 普通员工包与顶级架构师 | 业务端 14 个和控制面 53 个包共用 SDK 路由，经原员工任务准入并保留同步业务回执。手写的顶级架构师保留原审查输出，删除独立执行文件。来自已安装确定性只读审查的“驳回”属于业务判断；原工具调用仍保留实际执行状态和证据。 |
| 私有员工包 | 从现有签名安装、授权账号及所属工作区解析脚本。执行前再查安装及权限，重放时使用原运行及文件摘要。安装撤销和交付文件变化分别返回原接口的受控错误及待核对状态。 |
| 工作流员工 Mod | 当前清单有标签打印、出货管理及收货确认三个脚本。公开静态状态读取清单；需要业务数据的发货查询使用原任务登记和原出货端点。保留第四个历史地址，按实际安装返回可用性。 |
| 群聊工单 | 桌面 IM 和移动群聊由 `WorkDispatch` 按原群消息提交同一 SQL 计划，调度器执行原步骤。删除只有测试直接唤起的逐人执行器；超级员工与已配对桌面的实际传输继续使用现有实现。历史文件及旧员工工单仍可从原运行读回。 |
| 员工管理端整数记录 | 原请求键、租户、员工、运行及工具调用共同核对新任务回执。未建立可信关联的历史行保留原审计语义。真实审批由原 Agent 审批工作台处理。 |
| 导入工作台 | 申请、原任务、停驻队列在同一宿主事务登记。获批、拒绝、过期均核对原申请并保留终态、在途执行权与已交付的文件。 |
| 三种员工事件 | 宿主留存事件的租户及原始授权定位。消费时按当前会籍、原员工和安装清单复核，重放沿用原任务号。 |
| 审批计划与修订快照 | 两个调用方使用 `workflow_types.plan_to_dict`，保留原 JSON 字段和嵌套值。旧修订读者有单独的缺省风险规则。 |

## P2 认知调用与外部合同

| 实际调用 | 原实现与回归依据 |
|---|---|
| 宿主及 Planner Mod 的意图预览 | 使用原本地规则识别和九字段投影。宿主预览从登录会话登记原回执，匿名调用保留原响应格式。移除两个转发函数。 |
| BERT 单条、批量和 SDK 预测 | 分词、设备上的输入、模型调用和分数计算共用一处实现。SDK 保留延迟加载及低置信度处理，宿主保留可选概率和模型自带的标签映射。 |
| DeepSeek 业务和 SDK 接口 | 经同一次结构化调用执行。两者保留各自的失败响应和缓存命名；带当前账号、租户或历史的请求直接使用绑定的模型。超时、拒绝、格式修补和同步调用有独立回归。 |
| Neuro 意图处理与 SDK 协调器 | 已提交后超时，保留原事件编号与待核验回执。沙盒未授权、模型限流和可证实未提交分别走原有拒绝或本地回退。用实际 SQLite 写入计数，核验一次提交、相同事件重读及不同租户结果隔离。 |
| 小X 主模型与备用模型 | 原模型明确配额拒绝时，`ModelRouter` 在原账户与资金范围内核对任务所需能力。恢复沿用原冻结选择。 |
| 工作流风险与重试 | `planning_graph_policy` 使用原工具目录校验首次执行和恢复时的步骤。已登记的可重试资格只接受布尔值，保留原风险等级和无效参数错误。 |

## 调用方审计口径

对施工中的 5,798 个受 Git 跟踪的产品 Python 文件扫描静态导入。两个 LangGraph 拼接源码片段不能单独按完整模块解析。此次快照中，目录之外直接引用 `app.legacy` 的非测试文件有 22 个，直接引用 `app.domain.shared_services` 的有 144 个，直接引用 `planner_compat` 的有 3 个。数量包括非测试脚本；静态 Python 导入无法覆盖字符串加载、外部 Mod 和已交付客户副本。各文件的运行职责、替代调用和行为等价需另行复核。

## 验收边界

原仓迁入后曾有 8 个测试模块收集报错。清退独立仓未使用的跨仓发布器、官网和静态分析结果后处理测试副本后，已在本轮集成树完整收集 55,645 个测试实例。保留的数据、媒体、浏览器、移动和权限契约改从现行入口执行。全量收集只验证测试可发现。领域套件 1,289 项通过；在真实 PostgreSQL 16.2 上启用双数据库用例，事务及数据库套件 601 项通过。Mod SDK、考勤和 Mod 用例 1,522 项通过，其中考勤工作簿与指定原仓提交的商店模板逐字比对。独立商店与官网使用指定来源的 8 份原文件复核账号契约与负控，21 项通过。源码构建、手动登记回滚声明、隔离数据库回归以及真机验收各用各自的证据签收。

## 十五项工程能力的调用链与验收范围

核查基线为 [xcagi/XCagi 主干 0bd29ba8](https://github.com/xcagi/XCagi/commit/0bd29ba8deb1b3145c88a92a53b011f8ab036b21)，仓库 ID 为 1484367460。下表中的文件路径均来自该提交。候选变更和测试回执列在表后，合入及主干复验须按实际提交另行记录。

| 能力 | 入口、输入与结果 | 权限、状态与故障处理 | 可签收的证据和仍缺的结果 |
|---|---|---|---|
| 01 全仓理解 | [文件授权与同步入口](../../app/fastapi_routes/local_file_access.py)将授权目录交给[增量索引器](../../app/application/local_file_access/indexer.py)，按大小、修改时间和摘要更新文档。[代码核验员工](../../mods_admin/_employees/code-validator/backend/employees/code_validator.py)对传入的 Python 源码执行 AST 检查，返回行号与问题。 | 索引器重新核对设备、用户及租户授权，在 local-files 数据集与 SQL 文件记录中保存索引状态。撤权后清理已索引文档。[文件类型规则](../../app/application/local_file_access/paths.py)允许文档、Markdown、JSON 等，未包含 Python、TypeScript 或 Go 源文件。 | [文件增量、删除与类型过滤](../../tests/test_application/test_local_file_access.py)和[向量投影重建](../../tests/test_application/test_dataset_retrieval_consistency.py)的三个选定用例通过。尚缺跨文件符号解析、跨语言调用关系及跨仓增量索引进入真实任务的回执。 |
| 02 推理与规划 | [复杂度评估](../../app/application/agent_runtime/task_complexity.py)接受任务事实与工具证据。[任务层级工具](../../app/infrastructure/xiaox/hierarchy_tools.py)把原目标拆为有依赖和版本的节点，核验方读取当前树与业务回执。 | 工具范围受原运行授权约束。树版本与调用记录保存在原运行元数据。未展开子目标和版本变化会阻止旧结论覆盖当前任务。 | [层级集成](../../tests/test_agent_runtime_hierarchy_integration.py)覆盖三层展开、两个数据库写入、重放及旧核验失效。该测试使用受控 SDK 决策和评审响应，复杂真实需求的正确规划率待测。 |
| 03 通用 Agent 循环 | [任务网关](../../app/application/agent_runtime/gateway.py)把消息、主体、路由与预算绑定到原运行。[小X执行循环](../../app/application/agent_runtime/xiaox_runtime.py)读取工具回执与未完成节点，选择继续、等待、核验或结束。 | 宿主限制可用模型与工具，队列和 SQL 原运行保留阶段、预算和调用身份。[完成态分类](../../app/domain/task_lifecycle/agent_runtime_results.py)综合业务回执和原目标核验。无进展达到阈值后阻停。 | 层级集成的负控验证了模型连续宣称完成时仍停止并返回未完成。真实模型在多个任务分布上的成功率、用时与成本待验。 |
| 04 上下文 | [对话历史读取](../../app/application/ai_chat/dialogue_memory.py)按会话身份读回原轮次。[目标准入](../../app/application/agent_runtime/goal_admission.py)将原请求、历史约束与所需证据冻结到运行。[窗口管理器](../../app/application/agent_orchestrator/context_window_manager.py)按模型预算处理消息、摘要和最近一轮。 | 会话键与持久主体绑定。摘要记录覆盖范围和原文指纹。过期指纹不能复用，最新输入或必需内容超出预算时返回明确错误。目标合同留在原运行。 | 层级集成验证 SQL 计划保留历史义务、最大树保留全部未完成节点 ID。尚需逐入口核对窗口管理器调用，复验跨会话压缩后目标、约束与证据均可恢复。 |
| 05 技能与 Mod | [准入的技能召回](../../app/application/agent_runtime/goal_admission.py)按任务文本调用[技能规则加载器](../../app/application/skills/skill_registry.py)，将匹配内容写入目标资料。[Mod 生命周期](../../app/infrastructure/mods/management/lifecycle.py)管理已安装扩展的加载和卸载。 | 规则来自宿主配置的技能目录，进入上下文后仍受实际工具授权约束。安装包、安装回执和运行期订阅分别由原 Mod 设施维护，卸载时移除其订阅。 | [安装包生命周期用例](../../tests/test_infrastructure/test_mod_bundle_lifecycle.py)可定位。尚缺从独立验收任务生成技能、作为有版本的 Mod 发布，以及卸载后跨 worker 撤权的同链证据。 |
| 06 Hooks 与事件 | [Mod 管理器](../../app/infrastructure/mods/mod_manager.py)注册扩展 Hook，[出货业务服务](../../app/application/shipment_app_service.py)触发业务事件。[Hook 管理器](../../app/infrastructure/mods/hooks.py)按事件分发回调。 | 注册上下文绑定 mod_id，订阅表属于当前进程。注册失败可按 Mod 取消订阅。原业务写入另经宿主权限与审批。NeuroBus 的持久交付与重试有单独的[跨进程测试](../../tests/test_neuro_bus/test_redis_streams_multiprocess.py)。 | 不能将进程内回调计为已持久投递。尚缺模型调用、文件修改、测试、审批、异常等各事件完整的拦截、落盘和故障补偿对照。 |
| 07 MCP 与工具 | [SDK HTTP 入口](../../app/infrastructure/xiaox/mcp_server.py)将列举和调用交给受控工具桥。[工具规范](../../app/application/agent_orchestrator/tool_spec.py)合并[外部 MCP 注册表](../../app/application/tools/mcp/registry.py)发现的动作与模式，调用时复核配置。 | 私有端点校验当前运行令牌与受众。发现快照受配置摘要和有效期约束。业务调用沿原回执处理。已发出且结果未知时保留待对账状态。 | [MCP 回归](../../tests/test_application/test_mcp_tools.py)与 [SDK 端点回归](../../tests/test_application/test_xiaox_mcp_tools.py)覆盖禁用、模式约束、业务失败及令牌范围。#108 另验冷启动超时处理。GUI、Shell、API 间按成本和成功率动态选择仍待同任务对照。 |
| 08 多员工协作 | [子任务合同登记](../../app/application/agent_orchestrator/subtask_contract_sql.py)在父运行事务中登记子任务身份、执行者、父子链接与预算。[原调度器](../../app/application/agent_orchestrator/task_dispatcher.py)按队列租约让 worker 执行。 | 父运行锁与版本、子合同摘要、任务身份及租约代际保护认领。待对账的业务效果会阻止交接重试。已登记子结果从原 SQL 运行读取。 | 三层任务集成验证同一合同内的子写入与回放。#97 修正同一进程的协调线程并发启停。千轮父子交接无误锁、多进程故障接管及独立岗位评审仍需分别计量。 |
| 09 长期工程记忆 | [原目标召回](../../app/application/agent_runtime/goal_admission.py)以当前所有者与任务消息查询[用户记忆服务](../../app/application/user_memory_vector_app_service.py)，将获准命中、来源或不可用状态带回任务。 | 权威记忆记录与向量搜索投影分别保存。召回过程中复查主体。投影滞后时须以当前所有者、现行修订与删除状态约束回读。 | #107 验证向量命中全部低于分数下限时能回读同一所有者确认的事实，并在下一任务提示中观察到来源。[回归文件](../../tests/test_user_memory_recall.py)可定位。真实项目任务的收益、过期冲突治理和跨 Persy / 员工记忆的等价性待验。 |
| 10 持久执行 | [持久运行仓储](../../app/application/agent_orchestrator/run_sql_repository.py)保存运行、步骤与回执。[启动对账](../../app/application/agent_orchestrator/stale_run_reconciler.py)根据原任务、租约、检查点与待决效果决定续排、等待核验或终止。 | 保留有效租约、原审批和已执行步骤。未知副作用须核对原回执。重排在既有队列中进行，核验失败不推断成功。 | [调度器回归](../../tests/test_application/test_task_dispatcher.py)覆盖停止派工后的续租和恢复。跨设备恢复、真实外部 API 提交后丢响应和长期重复副作用率仍待实证。 |
| 11 自主软件工程 | [开发动作核验](../../app/application/agent_orchestrator/verification_development.py)将获批工作区、文件、Git 身份和原生 pytest/JUnit 绑定到回执。[工程 CI](../../../.github/workflows/engineering-checks.yml)在候选和主干运行已登记检查。 | 原 SQL 审批和冻结的测试配置约束开发动作。文件或收集范围变化须重新核对。PR、独立评审、合入和合入后的运行各有独立身份。 | 本轮 PR 由对话中的工程代理发起，变更及测试结果可从 GitHub 回查。尚无由部署中的 XCAGI 独立完成需求、修改、评审、合入直至客户签收的整链回执。 |
| 12 安全与权限 | [工具准入](../../app/application/agent_orchestrator/tool_permission.py)依据当前主体、租户与动作检查权限。[审批事务](../../app/application/agent_orchestrator/approval_transaction.py)把决策绑定到原运行和步骤。 | 关键决策由程序执行。审批消费和原动作的 SQL 状态可回查。宿主对授权失效、身份冲突或不确定提交返回拒绝或待核验。 | [已注册能力的正负控](../../tests/test_application/test_registered_capabilities.py)包含过期主体、冲突请求、未知回执及阻止重复派工。全工具执行中撤权、恶意仓库指令与跨租户组合尚待端到端验证。 |
| 13 自主学习 | [反馈消费者](../../app/neuro_bus/routing/learning_consumer.py)从原任务结果筛选样本，按根任务划分留出集，产生候选、评估及受审核的发布请求。 | [学习投影与检查点](../../app/infrastructure/neuro_learning.py)存于宿主 SQL，按范围和租约推进。[发布审批摘要](../../app/neuro_bus/routing/policy_release.py)限制晋级。基线的已审核摘要集合为空，晋级会被拒绝。退化或撤销触发条件可进入原回滚分支。 | #93 的 13×3 任务验收检查真实模型记录与原始试次，和路由策略训练的留出集用途不同。未取得生产审核晋级、真实留出集改善幅度或灰度业务收益。 |
| 14 递归自改进 | [CI 自愈](../../../.github/workflows/fhd-ai-self-heal.yml)分析失败，将可处理事项送往[问题派工](../../../.github/workflows/fhd-ai-issue-implement.yml)及 [Para 工作流](../../../.github/workflows/fhd-para-github-worker.yml)。[候选发布器](../../scripts/autonomy/publish_para_candidate.py)核对运行、制品和摘要。 | 受保护引用、原任务授权与独立审核约束候选交付。运行和制品为 GitHub 原始记录。[升级回滚验收](../../../.github/workflows/fhd-upgrade-rollback-evidence.yml)另行读回指定证据，须使用实际授权的制品。 | 目前能定位到派工、候选和回滚验收设施。仍缺同一缺陷、同一制品的受控灰度、性能变化、回滚后恢复及业务复验记录。 |
| 15 L4–L6 自治 | [宿主自治准入](../../app/application/tenant_workspace_prefs.py)从 SQL 生命身份、企业权益、目标等级和[独立认证核验](../../app/domain/identity/certification.py)决定是否允许请求。[WG 证据工作流](../../../.github/workflows/fhd-closure-evidence-report.yml)产出验收资料。 | #86 将租户、life_id、源码、发行件、部署摘要、有效期与独立签名的撤销状态纳入核验。证书或状态过期、撤销、身份不符均须拒绝。测试用信任键不具生产授级权。 | #86 有专项门禁与隔离签名正负控。仍需生产信任键、独立签发及撤销分发，以及符合 WG11/WG12 的长期运行、恢复和经营原件。本轮未签发任何自治等级。 |

### 候选与独立复验记录

| 候选 | 可追溯的验收范围 |
|---|---|
| [#113 Python 符号定位](https://github.com/xcagi/XCagi/pull/113) | 代码校验员工复用已解析的 AST，可按限定名返回传入源码中的声明类型、行范围和源文本摘要。集成入口为原员工 HTTP 路由。仓库级文件发现、跨语言解析和增量符号索引仍待接通。 |
| [#93 真实模型留出验收](https://github.com/xcagi/XCagi/pull/93) | 将原 13 项任务的三轮验收接到根工作流，核对源码、数据集及原始记录。该 PR 记录的基线尝试中，39 次均返回 runtime_login_required，实际模型执行为 0 次。没有可计入成功率的真实模型结果。 |
| [#97 调度器启停](https://github.com/xcagi/XCagi/pull/97) | 与远端候选 c125800e 同一文件树的本地检出中，三项新增回归在旧代码复现，在修复后与三项既有启停回归一同通过。扩大到 84 项后，78 项通过、5 项需要 PostgreSQL 服务、1 项超出原有 3 秒首次派工门槛。该超时也在原主干复现，候选在先运行一次实际步骤后复测通过。 |
| [#107 确认记忆回读](https://github.com/xcagi/XCagi/pull/107) | 真实落盘的确认记忆和滞后的 SQLite 向量投影用于验证分数下限、删除与租户隔离。PR 登记七组共 63 项通过。此处验证提示构造函数取得已确认的原事实，未衡量任务成功率提升。 |
| [#108 MCP 超时处理](https://github.com/xcagi/XCagi/pull/108) | 候选在独立 Python 进程验证原协程取消、仅调用一次、返回未知且须对账，处理超时未引入模型 SDK。MCP、模型异常分类及重试三组共 150 项通过、零跳过。未调用外部生产工具。 |
| [#86 自治认证绑定](https://github.com/xcagi/XCagi/pull/86) | 已在候选上核对身份门禁[专项步骤](https://github.com/xcagi/XCagi/actions/runs/47558686774/job/145794700444)及隔离正负控。生产签发、有效撤销状态分发和真实运营结果另验。 |

竞品盲测还需要冻结双方产品版本、模型、工具权限、预算、任务集和独立判分规则，并保留逐题的执行、恢复与成本记录。当前回执没有同口径 Claude Code 成绩。

## V3 四十项初始盘点

基线 `xcagi/XCagi@0bd29ba8deb1b3145c88a92a53b011f8ab036b21`，仓库 ID `1484367460`。本节按 V3 编号索引。历史 V1 回执对应的是另一份 60 项清单，同号含义可能不同。V1 的 60 行中有 3 行写明有限范围核验、55 行部分完成、1 行记录代码缺口、1 行待外部验收。引用 V1 只用于定位证据与调用方，状态需在本轮 SHA 另行核实。

### 盘点范围与分母

以 `git ls-tree -rz --full-tree 0bd29ba8deb1b3145c88a92a53b011f8ab036b21` 的文件对象为准，包含 13,191 个受版本控制的文件，13,160 个在 `xc/` 下。部分路径的文件数如下。

| 路径 | 文件数 | 路径 | 文件数 |
|---|---:|---|---:|
| xc/app/ | 2,373 | xc/tests/ | 2,275 |
| xc/docs/ | 3,290 | xc/frontend/ | 1,952 |
| xc/scripts/ | 655 | xc/alembic/ | 93 |
| xc/mods/ | 530 | xc/mods_admin/ | 217 |
| xc/config/ | 50 | xc/packages/ | 259 |
| xc/desktop/ | 125 | xc/mobile-flutter-poc/ | 434 |
| xc/admin-console/ | 97 | .github/workflows/ | 13 |
| xc/.github/workflows/ | 55 | | |

可独立复算的声明数来自固定提交的原始注册表。`xc/config/ssot.yaml` 登记 34 个域并全部声明启用。`ci_test_scopes.json` 有 40 个测试组，与 V3 四十项分别维护。`neuro_bus_events.yaml` 登记任务事件、NeuroBus 事件和应用桥接三个事件流。`duty_roster.json` 登记 6 个部门，`workflow_employee_catalog.json` 有 6 个拆分条目和 4 个历史单体员工 ID。两个 Mod 源目录共有 88 个名为 `manifest.json` 的文件。文件数、配置声明、实际安装数、可调用组件数及端到端业务数分别计量。全仓组件和全链路的完成率分母仍待逐条确认真实消费者、部署及历史兼容依赖。

### V3 工程索引

“主干入口”是固定 Git 树中存在的源码或登记源；“待核范围”保留未证明的终态。除标有 DISCOVERED 或 BLOCKED 的具体范围，其余方向的全项终态为 UNKNOWN。下表中的路径省略 `xc/`，以 `.github/` 开头的路径位于仓库根。

| V3 | 工程 | 对应 V1 | 主干入口 | 待核范围或已确认问题 |
|---:|---|---|---|---|
| 01 | 目录 | 01、57 | `docs/FEATURE_MAP.md`、`config/product_lines.yaml` | 三条产品线的对外依赖、客户副本和兼容存量 |
| 02 | 分层 | 07、13、58 | `scripts/dev/check_layer_ratchet.py`、`scripts/dev/layer_ratchet_baseline.json` | 例外项的语义依赖及迁移等价性 |
| 03 | 版本 | 03、55、60 | `VERSION.md`、`scripts/dev/verify_version_anchors.py`、`config/release_train.json` | 制品内嵌版本和已安装版本读回 |
| 04 | 配置 | 04、39 | `config/ssot.yaml`、`config/host_profile.schema.json` | 部署覆盖、错误配置与实际运行值 |
| 05 | 依赖 | 05 | `uv.lock`、`pyproject.toml`、`frontend/package-lock.json` | 各支持平台的锁文件安装、可选依赖和启动 |
| 06 | Agent Runtime | 06、12、13 | `app/application/agent_runtime/chat.py`、`gateway.py`（同目录） | 普通聊天入队链可定位；外部和动态 Mod 全范围未证 |
| 07 | Agent Loop | 07–09、19 | `app/application/agent_runtime/xiaox_runtime.py`、`app/application/agent_orchestrator/step_execution.py` | 迭代终止、取消、反思、结果核验的全入口等价性 |
| 08 | 认知 | 24 | `app/application/agent_runtime/task_complexity.py`、`app/neuro_bus/routing/cognitive_router.py` | 按真实模型、租户及场景冻结选择并读回 |
| 09 | 模型执行 | 08、33、34 | `app/infrastructure/xiaox/model_gateway.py`、`app/infrastructure/llm/model_router.py` | 真实模型回执、取消/超时、外部费用 |
| 10 | 任务规划 | 07、09、26 | `app/application/agent_orchestrator/plan_revision_storage.py`、`app/domain/task_lifecycle/hierarchy.py` | 复杂 DAG 修订后父子结果及交付 |
| 11 | 工具 | 11、47 | `app/application/agent_tool_registry_store.py`、`app/application/tools/mcp/registry.py` | 动态安装至撤权、各工具实际副作用回读 |
| 12 | 工作流 | 07、09、13 | `app/infrastructure/workflow/langgraph_runtime.py`、`app/application/workflow/checkpointer.py` | 所有业务图在真实重启下回放 |
| 13 | 调度 | 10、12、20 | `app/application/employee_runtime/scheduler_canonical.py`、`app/application/agent_orchestrator/task_dispatcher.py` | 多节点接管、取消和千次并发交接 |
| 14 | 多 Agent | 12、26、48 | `app/application/employee_runtime/handoff_commit.py`、`app/application/agent_orchestrator/subtask_contract_sql.py` | 并行员工完整交接样本、零误锁 |
| 15 | 任务身份 | 14 | `app/application/agent_orchestrator/run_sql_repository.py`、`app/domain/task_lifecycle/hierarchy.py` | 跨端、跨工具 step/trace 与父子关系读回 |
| 16 | SQL 账本 | 15、40、41 | `app/application/agent_orchestrator/run_sql_repository.py`、`task_execution_sql_repository.py`（同目录） | 历史数据写者及全部业务旁路 |
| 17 | 生命周期 | 16 | `app/domain/task_lifecycle/machine.py`、`app/application/agent_orchestrator/run_lifecycle.py` | 各 API、端侧、外部回调的状态等价性 |
| 18 | 数据库访问 | 40–42 | `alembic/`、`app/db/session.py` | 客户历史库迁移和正反向数据对账 |
| 19 | 缓存 | 45 | `app/middleware/global_rate_limit.py`、`app/neuro_bus/rate_limiter.py` | 实际 Redis 多节点切换与业务缓存全域失效 |
| 20 | 事件 | 20、44 | `config/neuro_bus_events.yaml`、`app/neuro_bus/storage/dead_letter_replay.py` | 各消费者确认和生产重放/去重 |
| 21 | 故障恢复 | 18、19、44 | `app/application/agent_orchestrator/stale_run_reconciler.py`、`verification_recovery.py`（同目录） | 实际部署的 72 小时故障窗口及独立外部副作用对账 |
| 22 | 记忆 | 27–29、32 | `app/application/memory_v2_facade.py`、`app/application/persy_memory_app_service.py` | 终态回执、全部写入者与跨部门授权 |
| 23 | RAG | 29、30 | `app/application/dataset_rag/rebuild_coordinator.py`、`app/infrastructure/rag/dataset_vector_sqlite.py` | 各向量后端及真实文档检索质量 |
| 24 | 上下文 | 08、27、28 | `app/application/agent_orchestrator/context_window_manager.py`、`app/infrastructure/llm/invoke.py` | 经压缩、重启及跨会话后保留同一组业务约束 |
| 25 | 技能 | 11、47–49 | `app/application/skills/skill_registry.py`、`app/mod_sdk/employee_tool_registry.py` | 安装态/撤销态是否均流经当前宿主权限 |
| 26 | 经验学习 | 31 | `app/neuro_bus/routing/learning_consumer.py`、`online_learner.py`（同目录） | 已核验经营结果由后续真实任务消费 |
| 27 | 学习晋级 | 31、34 | `app/neuro_bus/routing/policy_release.py`、`scripts/dev/autonomy_evolution_evidence.py` | 独立评审、100 组留出、灰度监控与回滚实证 |
| 28 | 生命身份 | 21–23、36 | `app/domain/identity/__init__.py`、`app/application/tenant_workspace_prefs.py` | 真机升级和授权迁移后的身份读回 |
| 29 | 账号权限 | 32、36、37、39 | `app/db/models/permission.py`、`app/application/agent_orchestrator/tool_permission.py` | 多租户、多角色和全部端点的业务授权矩阵 |
| 30 | 审批安全 | 17、37、39 | `app/application/agent_orchestrator/approval_transaction.py`、`approval_grant.py`（同目录） | 全业务执行前复核、实际撤权生效 |
| 31 | 预算计费 | 33、35、38 | `app/infrastructure/billing/model_reservation.py`、`model_usage.py`（同目录） | 外部钱包和账单、实付与退款的独立对账 |
| 32 | ERP | 19、41、50、51 | `app/mod_sdk/erp_repository_registry.py`、`app/application/agent_orchestrator/result_verification.py` | 各业务线原件、账本和客户签收 |
| 33 | Mod 与员工 | 47–50 | `config/workflow_employee_catalog.json`、`app/infrastructure/mods/registry.py` | 已安装清单与已签名制品、跨 worker 撤权 |
| 34 | 多端 | 36、52–56 | `config/product_lines.yaml`、`docs/desktop_platform_parity_ssot.md` | 四端同账号、同任务、安装升级与业务回读 |
| 35 | L1–L6 | 25 | `app/domain/identity/certification.py`、`scripts/dev/autonomy_operating_gate.py` | DISCOVERED：基线 v1 回执缺 tenant/life 和撤销绑定；#86 处理中。生产验收 BLOCKED，固定构建未配置独立审核公钥 |
| 36 | 战略经营 | 22、26、35 | `app/application/enterprise_cognition/goals.py`、`execution.py`、`outcomes.py`（同目录） | 跨 30/90 日授权、客户、财务与战略复盘 |
| 37 | RSI | 22、59、60 | `.github/workflows/fhd-ai-issue-implement.yml`、`.github/workflows/fhd-ai-self-heal.yml` | 单一真实变更经过独立审核、授权发布、效果验证与回滚 |
| 38 | 测试与 CI | 02、59 | `.github/workflows/engineering-checks.yml`、`config/ci_test_scopes.json` | 每个门禁绑定实际 SHA、零虚假跳过、按业务结果核验 |
| 39 | 可观测与资源 | 44–46、58 | `app/neuro_bus/tracer.py`、`app/application/agent_orchestrator/run_diagnostics.py` | 真实压力下资源曲线、模型重复调用和跨端 trace |
| 40 | 商业交付 | 03、21、50、55、60 | `.github/workflows/fhd-release-convergence-readback.yml`、`config/product_lines.yaml` | DISCOVERED：基线配置 8 项工作流声明仅 1 项在本仓给定位置存在，见下文；同 SHA 制品、四端设备、客户签收仍须外部回执 |

### 已定位的权威实现与调用方

每行的分类限于所述业务切面。H 表示有实现、仍缺对应环境的完整业务验收。C 表示可定位缺口。测试路径用于复查本次样本和已有回归，测试执行情况须以正文所列回执为准。

| 类别及切面 | 上游、真实输入与执行权威 | 输出及实际消费者 | 权限、预算、持久化与恢复 | 验收范围与剩余证据 |
|---|---|---|---|---|
| H 聊天首次入队 | `agent_runtime/chat.py::_run_runtime_chat` 将用户消息、上下文交给 `gateway.run_runtime_task`；`run_runtime_task_async` 调 `SQLAlchemyAgentRunRepository.create_task_run` | 返回原运行及是否首次创建；队列记录给 dispatcher，网关显式唤醒 dispatcher | 网关核父任务归属、获准模型路由和 AI 预算元数据；task、run、首条队列在同一 SQL 事务。重复请求沿用原任务；执行权分开管理 | 核到三个代码调用点及事务边界。缺跨端真实模型结果、独立客户回读 |
| H 员工 Cron | `employee_runtime/scheduler_execution.py` 从已注册定时作业及其调度时刻调用 `scheduler_canonical.submit_occurrence` | 原任务回执进入正常队列或待审批队列，由 dispatcher/审批工作台消费 | 按员工、租户和原作业核对，事务内写执行记录与队列；回读曾登记时刻供重放。模型费用归下游 | 核到正常和待审批两个入队分支。缺生产跨节点租约恢复与千次交接 |
| H 审批到队列 | `fastapi_routes/domains/agent/agent_routes.py` 以现有 run 和审批主体调用 `approval_transaction.approve_and_enqueue` | 验证 grant 后 `_consume_and_enqueue`，更新原 run 并调用 `enqueue_in_session`；worker 消费原队列 | 原运行、主体、令牌及审批状态参与校验；审批到期另行裁决，消费和再入队使用同一会话。下游工具仍有自己的准入 | `tests/test_application/test_approval_transaction.py` 包含拒绝、进程死亡、事务边界和执行权占用对照。真实业务全域待验 |
| H 重启恢复 | `task_dispatcher.py` 调 `stale_run_reconciler.reconcile_stale_running_runs`，读取原运行、队列、租约及检查点 | 原 SQL 记录恢复到可领取状态或进入待核验；消费者仍为原队列/核验流程 | 识别当前任务所有权和副作用。恢复核对检查点、原在途请求；缺乏依据时保留对账状态。此层未独立建立预算来源 | `tests/test_application/test_stale_run_reconciler.py` 包含已提交写入后进程退出、回放、旧任务代际、原运行与队列原子性。72 小时生产恢复率未知 |
| H 知识库重建回读 | `dataset_rag_app_service.py::start_rebuild_index` 调 `RebuildCoordinator.start_rebuild_index`；步骤核验由 `verification_readback.py` 调 `verify_agent_rebuild` | 返回 job 身份并对照原 dataset 的持久任务，形成已准入、已完成、失败或无法判定的回读 | 检查 dataset/tenant 及权限、旧快照、原 job、attempt；失败认领可复核；核验路径仅观察。模型预算是否适用于外部 embedding 要另查 | 核到写入和读回的两个不同调用方；全后端替换、真实文档召回与费用未核 |
| H 企业目标到执行 | `enterprise_cognition/goals.py::GoalService` 管目标；`execution.py::EnterpriseExecutionService.plan` 获取该目标并按 tenant/actor/mod/request 生成任务，调用原 runtime gateway | 复用或创建 run 后再次检查 task、digest、主体及父任务；`outcomes.py::observe_terminal_run` 读取终态原证据 | 单个目标按租户/主体/Mod 定位，任务及结果读既有仓储；真实财务预算及经营到账需独立账本 | `tests/test_application/test_enterprise_cognition_api.py` 是工程验收入口之一；缺实际季度及 30/90 日经营结果 |
| C 自治等级准入 | `tenant_workspace_prefs.enforce_autonomy_for_actor` 读取企业身份、选择等级、权益和独立认证，`_host_verified_autonomy_level` 读取部署绑定并验证签名 | `autonomy_facts` 生成独立字段；达到已选择、已授权和已认证等级才允许新增相关后台工作 | 基线 v1 Ed25519 payload 绑定源码、制品、部署摘要和时限；产品构建可信公钥元组为空。基线载荷不含 tenant/life 与撤销标识 | #86 承接，公开代码及测试签发不能激活生产授权。L1–L6 正式认证和实际运行等级均未知 |
| C 产品线发布状态 | `scripts/dev/product_lines_status.py::build_status` 读 `config/product_lines.yaml` 三条产品线；`render_doc` 把 workflows 列入发布状态文档 | `metrics/product_lines_status.generated.json`、`docs/PRODUCT_LINES_STATUS.md` 供验收和工程者消费 | 声明受版本控制，可从原配置重建；基线只检查产品路径和入口，对 workflows 原样投影。此读视图不触发部署、无运行预算 | 逐项比较 Git 树：桌面 0/3、商店 0/3、移动 1/2 本仓匹配。外部商店应标记其实际权属及来源，勿计作宿主 CI。已登记的根发布回读和 Windows、移动工作流应按各自覆盖面核对 |

### 本轮负控及未定指标

在该提交实际运行 `scripts/dev/autonomy_operating_gate.py` 的 `autonomy` 与 `agent-stability` 两个 profile。负控显式清空审核密钥并提供空证据目录，两次进程均退出 1。前者返回 `highest_certifiable_level=null`、L1–L6 全部 BLOCKED；后者返回 K01–K10 全部 BLOCKED。该试验验证门禁对缺失凭据的处理。正式生产审核凭据与外部部署的实际运行状态需从独立验收侧取得。

当前可计量的是 V3 方向完成入口定位 40/40、固定 Git 树枚举和上述 8 条具体切面的输入输出映射。组件收敛率、全链路闭环率、全仓缺陷修复率、主干合入率、工程通过率及生产验收率各自需要对应且冻结的样本清单。本轮尚无以本次样本外推这些比例的分母。未经多端部署、动态 Mod 清单与正式独立观察的组件保持待定，未把静态零引用组件列为 F 类。

固定基线的工程回归另行记账：`tests/test_scripts/test_autonomy_operating_gate.py` 87/87，`tests/test_application/test_independent_autonomy_certification.py` 9/9，调度器启动前恢复及恢复异常后继续启动两个既有用例 2/2，分别退出 0。曾尝试四套合并运行，137 项成功收集，进程随后以 137 退出；其余样本不能按该次执行登记通过。

### 本轮认领、变更和复验边界

| 工作项 | ↔ V3 | 已核事实与当前状态 | 关闭条件 |
|---|---|---|---|
| [#103](https://github.com/xcagi/XCagi/issues/103) / [#111](https://github.com/xcagi/XCagi/pull/111) 过期执行租约 | 13、15–18、21 | 基线与 #95 对照的 14 个用例各为 10 失败、4 通过，见 PR 记录。该 PR 已提交（IMPLEMENTED），读取缺失或损坏的运行投影时，保全原任务的待核实外部效果，健康任务可继续认领。查询时 PR OPEN，HEAD `07ea4e37f449d623bba99afbe9ad186b7a7a6c6a`。 | 固定候选门禁通过并合入，在实际 main 合入 SHA 复验；原作用域的生产故障验收另计。 |
| [#106](https://github.com/xcagi/XCagi/issues/106) 桌面 SQLite 备份 | 18、21、40 | IMPLEMENTING，施工范围为备份发布、调度发现和保留策略，沿用恢复端对可恢复数据库的要求。工单保持 OPEN。 | 空架构/损坏备份的负控、可用 SQLite 业务数据回读、修复后合入和主干复验；四端实际部署单列。 |
| [#112](https://github.com/xcagi/XCagi/issues/112) 产品线工作流 | 03、34、38、40 | TESTED（本地候选）。原基线 8 项配置仅 1 项为本仓根工作流，原控制面仍通过；新增两项回归均失败。候选保留本仓桌面和移动入口、列出商店外部验收来源；发布清单与 2 条新回归共 13 项通过。声明一个已移除的工作流，重新生成两份派生视图后，原 `ssot_cli.py check product-lines` 退出 1；恢复正确配置后退出 0。 | PR、托管 CI、固定合入 SHA 复验。产品线目录通过仅说明发布状态来源可追溯，正式部署与签收仍需原始回执。 |

本表冻结的分母为本轮新认领的 3 个问题。表内 3 个工单均为 OPEN，核对时没有本轮新增修复对应的主干合入/复验回执（0/3）。该数不能用于统计此前已合入的修复。固定基线的自治门禁相关工程样本 96/96 为两份完整测试文件（87+9），单列启动恢复专项 2/2；已登记候选的产品线专项为 13/13。全仓工程门禁、生产成功率和商业签收分别需要各自冻结的执行样本。真实验收沿用 [#99](https://github.com/xcagi/XCagi/issues/99)，未取得可核实的当前租户与部署凭据。
