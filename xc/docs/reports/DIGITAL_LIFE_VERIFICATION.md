# XCAGI 数字生命体施工台账

基线为 [xcagi/XCagi 的固定主干](https://github.com/xcagi/XCagi/commit/0bd29ba8deb1b3145c88a92a53b011f8ab036b21)，仓库 ID 为 1484367460。根 README P034、P036、I003、I033、I039、I045 定义固定主设备、企业主生命、身份与迁移。Git 树列出 13,191 个跟踪路径。扫描覆盖文件清单和相关符号，逐项追踪下表所列入口。根 CI 权威说明为 docs/CI_SSOT.md；本快照无受 Git 跟踪的 AGENTS.md。作者按开放 PR 与当前分支协调施工，未获取在线租约服务的回执。

| 序号 | 系统 | 源码或局部验证 | 已核对的行为 | 对应终态仍需的证据 | 现有源码 | 结论置信度 |
|---|---|---|---|---|---|---:|
| 01 | 生命身份 | 部分，候选修复 | 工作区从宿主 SQL 查主账号、企业所有者指针及原记录，个人升企业依原 UUID 绑定。缺损恢复与队列任务身份见本轮专项。 | 真实旧版安装包升级、跨设备凭据复核，以及全部技能/记忆对 life_id 的关联。 | [tenant_workspace_prefs.py](../../app/application/tenant_workspace_prefs.py) · [__init__.py](../../app/domain/identity/__init__.py) | 99/100 |
| 02 | 生命周期 | 部分 | 企业绑定、桌面热备份、恢复及资源门控分别有实现；本轮以重新打开实际 SQLite 副本核验原身份。 | 创建至冻结、归档、授权注销的同一主体全程操作与重开回执。 | [migrate.py](../../app/desktop_runtime/migrate.py) · [lifeline.py](../../app/neuro_bus/lifeline.py) | 97/100 |
| 03 | 自我认知 | 部分 | 管理上下文通过能力目录查询当前主体可用工具和员工能力。 | 同一员工的职责、能力局限、当前负荷和履历，在换模型后正确读回。 | [xiaoc_admin_context.py](../../app/fastapi_routes/xiaoc_admin_context.py) · [capability_catalog.py](../../app/application/capability_catalog.py) | 98/100 |
| 04 | 感知 | 部分 | 已认证的任务入口调用企业认知服务，从业务库提取观察及事件。 | 语音、视频、屏幕等所有输入归入同一主体事件，且能在中断后追查原信号。 | [task_routes.py](../../app/fastapi_routes/domains/agent/task_routes.py) · [perception.py](../../app/application/enterprise_cognition/perception.py) | 99/100 |
| 05 | 注意力 | 部分 | 神经处理器注册与注意力选择器参与路由，Lifeline 管约束。 | 在真实工作量下核验事件优先级、重复唤醒次数、预算耗尽和饥饿情况。 | [attention_selector.py](../../app/domain/neuro/cognition/attention_selector.py) · [lifeline.py](../../app/neuro_bus/lifeline.py) | 98/100 |
| 06 | 长期记忆 | 部分 | 已有 Memory v2 HTTP 入口、关系检索，以及回用前重验 ERP 来源的路径。 | 八种记忆在同一主体下的准确率、冲突、遗忘、跨租户隔离及换模型重读。 | [memory_v2_agent.py](../../app/fastapi_routes/domains/misc/memory_v2_agent.py) · [memory_reference.py](../../app/application/enterprise_cognition/memory_reference.py) | 98/100 |
| 07 | 人格连续性 | 部分 | 人格装配读取持久账号档案，仓储含 SQL/Redis；员工风格有独立注入入口。 | 多供应商实调用中，身份、职责、人格设置和原工作状态一并延续。 | [persona.py](../../app/application/ai_chat/compat/persona.py) · [persona_repository_impl.py](../../app/infrastructure/persona/persona_repository_impl.py) | 98/100 |
| 08 | 认知循环 | 部分 | 可定位意图处理、企业目标到执行及任务终态反思等子链。静态扫描未命中 cognitive_orchestrator.after_execution 的直接生产调用。 | 以同一生命、原任务和结果证据贯穿所列十一阶段，再触发下一轮并验证预算/停止。 | [cognitive_orchestrator.py](../../app/domain/neuro/cognition/cognitive_orchestrator.py) · [run_knowledge.py](../../app/application/agent_orchestrator/run_knowledge.py) | 97/100 |
| 09 | 需求与动机 | 部分 | 经营差距可产生待审批候选，应收款感知可提出目标。 | 八类动机共同服从职责、预算和人工停止的持续业务证据。 | [service.py](../../app/application/enterprise_cognition/service.py) · [perception.py](../../app/application/enterprise_cognition/perception.py) | 98/100 |
| 10 | 自主目标 | 部分 | 已能创建有主体与租户的目标，把获准目标交给原任务。 | 长期、中期、短期与即时任务的持续发现、责任交接及撤销。 | [goals.py](../../app/application/enterprise_cognition/goals.py) · [execution.py](../../app/application/enterprise_cognition/execution.py) | 99/100 |
| 11 | 独立思考 | 部分 | 认知处理包含反事实分析，企业认知服务可核对来源。 | 真实案例中预测与结果匹配度、主动补证与不确定性校准。 | [conscious_llm_handler.py](../../app/domain/neuro/cognition/conscious_llm_handler.py) · [counterfactual.py](../../app/domain/neuro/cognition/counterfactual.py) | 97/100 |
| 12 | 世界模型 | 部分 | 企业业务投影和观察类型区分快照、现况、推断、情景与未知。 | 跨客户、市场、设备和资金对象的来源、过期、矛盾与更正证据。 | [projection.py](../../app/application/enterprise_cognition/projection.py) · [world_observation.py](../../app/domain/enterprise_cognition/world_observation.py) | 99/100 |
| 13 | 行动执行 | 部分 | 编排器既有步骤执行器分派工具，留存执行、计量及核验记录。 | 同一业务交付的 GUI、浏览器、MCP、Mod 等实际环境原件及不确定副作用恢复。 | [step_execution.py](../../app/application/agent_orchestrator/step_execution.py) · [business_action_ledger.py](../../app/application/agent_orchestrator/business_action_ledger.py) | 99/100 |
| 14 | 持续工作 | 部分，候选修复 | 定时轮次进入权威调度；企业自治事件从宿主事件回执进入原任务队列。 | 无人提示下 8 小时、72 小时故障恢复、30 天连续工作，含原任务签收。 | [scheduler_execution.py](../../app/application/employee_runtime/scheduler_execution.py) · [triggers.py](../../app/application/employee_runtime/triggers.py) | 99/100 |
| 15 | 自主学习 | 部分，候选修复 | 学习消费者与恢复学习均有入口。此轮核对反馈发布至反思引擎后，软约束配置和晋级记录的写入顺序。 | 独立评估、获准发布、回滚，连续 7 天记录及 100 对照中净增至少 5 个成功任务。 | [learning_consumer.py](../../app/neuro_bus/routing/learning_consumer.py) · [self_reflection.py](../../app/domain/neuro/evolution/self_reflection.py) | 99/100 |
| 16 | 技能成长 | 部分 | 技能注册表负责发现/匹配，技能契约定义接口。 | 每位员工独立技能版本、熟练度证据、组合调用以及替换模型后保持。 | [skill_registry.py](../../app/application/skills/skill_registry.py) · [skill_contract.py](../../app/domain/neuro/cognition/skill_contract.py) | 98/100 |
| 17 | 自我反思 | 部分，候选修复 | 任务/选案反馈发布 evolution.reflect，注册的处理器调用已有反思引擎。 | 以独立业务结果证明反思后下一任务改善；待核对写入须有人工或独立对账。 | [run_knowledge.py](../../app/application/agent_orchestrator/run_knowledge.py) · [evolution_handler.py](../../app/domain/neuro/evolution/evolution_handler.py) | 99/100 |
| 18 | 递归自改进 | 部分 | 现有运行时缺陷提案、演进处理器和工程门禁可定位。 | 由 XCAGI 自身依原缺陷完成隔离实验、审查、灰度、真实效果核验与回滚的同一条记录。 | [runtime_self_fix.py](../../app/domain/neuro/evolution/runtime_self_fix.py) · [evolution_handler.py](../../app/domain/neuro/evolution/evolution_handler.py) | 98/100 |
| 19 | 内部状态 | 部分 | 能力目录从工作负荷、队列等执行事实投影运行状态。 | 同一生命状态对注意力、资源和工作方式的可重复影响及治理优先级。 | [capability_catalog.py](../../app/application/capability_catalog.py) · [lifeline.py](../../app/neuro_bus/lifeline.py) | 96/100 |
| 20 | 社会关系 | 部分 | 关系记忆检索按有效期和主体筛选，另有客户关系业务。 | 关系来源、授权可见范围、变更/撤销及跨角色长期读回。 | [relation_retrieval.py](../../app/application/user_memory/relation_retrieval.py) · [customer_relationship_mixin.py](../../app/application/customer_relationship_mixin.py) | 98/100 |
| 21 | 多生命体组织 | 部分 | 群聊工单走 WorkDispatch，员工交接检查授权，有派工与工作进度。宪章定义同企业成员共享一个主小 C。 | 不同员工各自生命档案、技能履历和认证绑定，同一真实跨部门交付的签收与责任回读。 | [work_dispatch.py](../../app/application/group_chat/work_dispatch.py) · [handoff_commit.py](../../app/application/employee_runtime/handoff_commit.py) | 99/100 |
| 22 | 自主经营 | 部分 | 获准企业目标可派工，成果读回服务与期间对账服务可定位。 | 授权企业的 30/90 天业务源账、成本/退款、独立财务对账与零越权支出。 | [outcomes.py](../../app/application/enterprise_cognition/outcomes.py) · [payment_reconciliation_app_service.py](../../app/application/payment_reconciliation_app_service.py) | 99/100 |
| 23 | 资源代谢 | 部分 | 任务预算与结果核验预算已有计量、准入与停止逻辑。 | 把时间、算力、存储、网络、模型和经营资金按主体归账；资源耗尽和休眠恢复实测。 | [budget.py](../../app/domain/task_lifecycle/budget.py) · [verification_budget.py](../../app/application/agent_runtime/verification_budget.py) | 98/100 |
| 24 | 安全治理 | 部分，候选修复 | 任务暂停/取消及子任务处理有入口；现有执行租约、工具门禁执行前重检。此轮限定自治事件的原生命。 | 全域零越权操作/支出、跨设备急停、会话撤销与在途外部副作用的原始记录。 | [run_lifecycle.py](../../app/application/agent_orchestrator/run_lifecycle.py) · [execution_lease.py](../../app/application/agent_orchestrator/execution_lease.py) | 99/100 |
| 25 | 独立认证 | 部分，见 PR #86 | 固定基线已有独立 Ed25519 签名、部署绑定和有效期验证；#86 候选加入租户、生命以及有时效的独立撤销状态。 | 生产独立审核公钥、当前部署的原始证书与状态发布，及九类能力验收。 | [certification.py](../../app/domain/identity/certification.py) · [tenant_workspace_prefs.py](../../app/application/tenant_workspace_prefs.py) | 99/100 |

## 本轮修复及验证口径

- 身份档案复用原宿主偏好表、SQL 写锁和 LifeIdentity。既有记录必须提供原始标识、所有者、租户字段、版本、创建时间；企业绑定仍存在而原档案缺失时中止重建。完整档案按原规则升企业并回读。
- 企业自治事件从受信任的宿主发布者取得 life_id，将其纳入已有事件回执的范围和摘要。消费、入队、审批恢复和工具准入沿原任务复核租户、生命与认证。旧高级自治事件缺少原生命证据时保留历史记录，需按当前授权重新发起。管理端的普通触发沿用现行合同。
- 计划选优与任务反思复用现有 evolution.reflect 总线处理器、软约束文件和反思账本。配置变更须符合现有可写字段；记录待写意图，再原子写入策略，最后登记晋级。两次持久化之间崩溃的候选保留待核对，迟到重放不能覆盖新策略。其他只提出建议的目标继续使用原合同。桌面反思台账读写采用原运行时的用户数据目录；显式路径优先，开发态原路径保持，包内无法核定主体的历史记录留在原地。
- 本轮收敛包括删除员工收件名单的重复投影入口，直接沿同一次清单发现结果构造原回执。身份、调度、记忆与执行仍由原组件承载。
- 本候选保留两条 PR 的父提交，并入 [PR #86](https://github.com/xcagi/XCagi/pull/86)。签发/撤销验证回归使用隔离审核材料，生产等级须绑定真正的部署和独立签发证据。共享 CI 修复来自 [PR #90](https://github.com/xcagi/XCagi/pull/90)。最终 CI、合入 SHA 及主干复验请沿 [本次 PR #120](https://github.com/xcagi/XCagi/pull/120) 的 GitHub 状态和带 SHA 的运行回执查验。

## 等级与运行验收

架构含 L4 持续工作机制与 L5–L6 学习/经营组件，尚缺统一闭环的实现证据。源码能定位 L3 类任务链、若干 L4 事件链与 L5/L6 子流程。此次只能认定明列的调用链和局部运行结果。部署实际等级未获独立核定。测试租户和可控模型配置只用于回归。三种商业模型实调用、100 轮复杂任务、8 小时/72 小时/30 天、7 天及 100 对照、真实跨部门交付、30/90 天独立财务对账均须分别提供原件。置信度表示对表内证据描述的把握，不是通过率。

## 宪章 V2.0 第二轮 · P003–P020（2026-12-06）

工程基线为 [主干 42d5a18](https://github.com/xcagi/XCagi/commit/42d5a187989017fe0a9b9d991036866d600fbc6e)。[根宪章](../../../README.md)规定目标。以下记录产品入口、核验范围及仍需补齐的原件。各行可独立复验，部署认证沿用 [#99](https://github.com/xcagi/XCagi/issues/99) 的独立流程。

| 条款 | 代码、测试与本轮结论 | 尚需核验 |
| --- | --- | --- |
| P003 小C | [生命身份](../../app/domain/identity/__init__.py)保留主账号、租户、身份版本；[企业目标](../../app/application/enterprise_cognition/goals.py)和[员工入口](../../app/application/surface_contacts.py)分别承载目标和组织工作单元。 | 同一生命在模型切换和长期运行中保持目标、记忆，并由后续任务验证成长效果。 |
| P004 命名 | [身份配置](../../config/ai_workforce.json)给客户展示小C、给平台内部展示小X；[联系人](../../app/application/surface_contacts.py)和[网页浮窗](../../frontend/src/components/FloatingChatAssistant.vue)、群聊新发件人和移动会话显示相应名称，保留原标识；已有消息正文按原记录读回。修复群聊额外读取安全存储导致的超时后，[Linux、macOS 完整 Flutter 套件与三端候选构建](https://github.com/xcagi/XCagi/actions/runs/47618407535)通过。 | 在客户设备上安装候选包，使用真实内部账号和既有群聊记录复验。 |
| P005 同源代际 | 展示名称从同一核心记录派生；[发布门禁](../../scripts/dev/autonomy_operating_gate.py)有稳定候选校验。 | 同一候选的内部验证、独立批准、客户升级和回滚后原身份与任务的读回记录。 |
| P006 企业独立成长 | [经验检索](../../app/application/replanning_experience.py)和[员工记忆隔离回归](../../tests/application/test_employee_memory_isolation.py)提供租户内证据。 | 一对授权企业的脱敏、撤权后停止收集及既有数据处置，再到稳定版通用能力的全链回执。 |
| P007 AI 员工 | [员工运行](../../app/application/employee_runtime/agent.py)和[员工身份边界测试](../../tests/test_application/test_employee_identity_boundary.py)可定位；联系人契约将核心数字生命体与员工岗位区分。 | 真实跨岗位交付中同一员工的技能、职责和记忆连续性。 |
| P008 Mod | [安装回执](../../tests/test_infrastructure/test_mod_install_receipts.py)、[回滚](../../tests/test_deep_mods/test_mod_rollback.py)和[卸载授权](../../tests/test_deep_mods/test_mod_uninstall_authorization.py)有独立回归。 | 外部发布的商品从购买授权、签名升级到客户设备回滚的同一组原件。 |
| P009 可选 ERP | 在没有 Mod 清单的独立 SQLite 宿主上，等路由就绪后复验启动、健康、存活探针和 OpenAPI，四项均返回 HTTP 200；[个人版 ERP 提示](../../app/mod_sdk/product_skus.py)指向企业及业务授权。 | 以第三方 ERP 作为业务事实源，回读其真实业务记录；另查历史兼容表对部署的影响。 |
| P010 无 Mod 宿主 | 无 Mod 源码环境下的定向回归覆盖身份、记忆、组织、权限、任务、学习、扩展和外接目录，159 项通过、2 项缺少可选 PyTorch 后端。HTTP 探测使用[被动节点](../../app/fastapi_app/lifespan.py)。 | 真实外部接入、完整工作负载，以及授权撤销和重启后跨系统读回。 |
| P011 个人与企业 | [工作区入口](../../app/fastapi_routes/workspace_prefs_routes.py)区分个人主账号与企业归属；个人偏好经账号范围持久化，ERP 继续检查业务准入。 | 真实账号贯通软件授权、会员、模型消费和 Mod 购买四类账。 |
| P012 默认智能权益 | [等级投影](../../app/domain/identity/__init__.py)和[接口回归](../../tests/test_routes/test_workspace_prefs_routes.py)核对默认 L1、有效会员、过期和越级拒绝。真实聊天入口与目标任务准入读取本人选择，较高等级同时核对当前会员合同和绑定该生命、租户及部署的独立认证。[准入回归](../../tests/test_application/test_independent_autonomy_certification.py)覆盖两个入口、撤权、过期和独立签名。 | 在真实市场合同、额度与服务端模型消费记录之间对账。 |
| P013 向下兼容 | [聊天等级选择器](../../frontend/src/components/chat/EnterpriseIntelligencePicker.vue)支持选择有效上限以下的等级，过期后标明原选择当前不可用。个人任务保留原有较低执行上限；所选等级缺少有效证据时，任务准入明确拒绝。 | 已有钱包回归覆盖按原账号预留及幂等结算；仍需以同一真实会员计划验证跨等级扣减、并发和退款对账。 |
| P014 六级智能 | 有效企业软件授权允许选择 L1–L6；[身份与认证](../../app/domain/identity/certification.py)以及任务授权分别核对。 | 用实际企业部署证书与撤销状态复验允许和拒绝的任务。 |
| P015 企业会员 | [支付页的会员目录](../../mods/bridge/xcagi-model-payment-bridge/frontend/views/model-payment/useMpMembershipPlans.ts)只展示市场返回的有效报价，目录不可用时支持重试；旧订单仍沿市场标识识别。 | 个人及企业购买同档计划的实际双倍额度、并发、优先级、高级模型和独立存储权益。 |
| P016 模型选择 | [路由器](../../app/infrastructure/llm/model_router.py)按资格、任务、容量和历史结果选择。默认使用小模型的审计原因已纠正。[网关](../../app/infrastructure/xiaox/model_gateway.py)核对预算。 | 对同一任务及可用账号路由取得可比较的当前报价，验证择低、升级及更换供应商后的准入。 |
| P017 员工模型 | [账号路由](../../app/application/agent_runtime/configuration.py)、[模型并发准入](../../app/infrastructure/llm/model_admission.py)和[员工事件预算](../../app/domain/employee/trigger_binding.py)已有共同入口。 | 对同一账号下两名员工分别设置模型偏好、可用范围、预算与并发，验证各自限制和同一账本。 |
| P018 分层记忆 | [#331](https://github.com/xcagi/XCagi/pull/331)已合入。员工私有与企业共享作用域按当前权威记录检索，覆盖跨人、跨租户、旧记录、纠正与撤回。[员工记忆测试](../../tests/application/test_employee_memory_isolation.py) | 生命、企业、部门、员工、任务、用户六层的授权矩阵，尤其部门调动和任务结束后的读写。 |
| P019 生命周期 | [重启恢复](../../tests/test_application/test_stale_handoff_recovery.py)和[显式控制](../../tests/test_routes/test_xiaox_control.py)覆盖对原任务的暂停、取消和恢复。桌面窗口与后台运行有独立生命周期。 | 真机跨关窗、断网、关机、重启的全序列；人工急停持续生效，仅由有权人恢复原任务。 |
| P020 自主决策授权 | [风险策略回归](../../tests/domain/test_autonomy_guard.py)覆盖已登记的关键操作。员工动作风险升级后是否仍允许自动授权，需要独立控制面维护人按 P020/I062 处理。 | 核对关键高风险任务的具名人工批准，并在审批撤销、预算耗尽、迟到执行与重启后保留拒绝证据。 |
