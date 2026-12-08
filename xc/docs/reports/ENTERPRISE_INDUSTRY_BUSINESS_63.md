# 企业行业业务验收目录

63 项选择沿用企业开户目录。综合型企业使用通用 ERP，其余 62 项各自解析到独立的行业 MOD。在企业版中，先选择行业并安装获准的包，再从包的业务菜单办理。行业身份、已安装包和账号权限是三个独立条件。

| 行业 | 可办理和查回的业务 | 包或基础能力 |
|---|---|---|
| 综合型企业 | 提交采购单、审批执行、按订单号查回明细 | 通用 ERP |
| 制造业 | 完工工序交接。按生产工单号建单，以班组交接单号登记分批验收和差异 | [general-manufacturing-industry](../../mods/industry/general-manufacturing-industry/manifest.json) |
| 机械与设备制造 | 机加工件交检。按机加工工单号建单，以检验交接单号登记分批验收和差异 | [machinery-equipment-industry](../../mods/industry/machinery-equipment-industry/manifest.json) |
| 电子与电器制造 | 装配批次送检。按装配工单号建单，以测试点收凭证号登记分批验收和差异 | [electronics-appliance-industry](../../mods/industry/electronics-appliance-industry/manifest.json) |
| 汽车与零部件 | 零部件线边交付。按线边配送单号建单，以线边点收凭证号登记分批验收和差异 | [automotive-components-industry](../../mods/industry/automotive-components-industry/manifest.json) |
| 新能源与装备 | 项目设备出厂交接。按项目装运指令建单，以设备点收单号登记分批验收和差异 | [new-energy-equipment-industry](../../mods/industry/new-energy-equipment-industry/manifest.json) |
| 涂料与新材料 | 成品批次经销交付。按ERP 出货单号建单，以签收验收单号登记分批验收和差异 | [coating-industry](../../mods/industry/coating-industry/manifest.json) |
| 化工与新材料 | 成品包装批次移交。按移交指令号建单，以批次点收回单号登记分批验收和差异 | [chemical-materials-industry](../../mods/industry/chemical-materials-industry/manifest.json) |
| 食品与饮料制造 | 成品批次冷链交接。按冷链发运单号建单，以到仓回单号登记分批验收和差异 | [food-beverage-industry](../../mods/industry/food-beverage-industry/manifest.json) |
| 纺织与服装 | 裁片外协交接。按外协加工单号建单，以裁片点收单号登记分批验收和差异 | [textile-apparel-industry](../../mods/industry/textile-apparel-industry/manifest.json) |
| 医药与医疗器械 | 器械包装批次交接。按批次移交单号建单，以点收凭证号登记分批验收和差异 | [pharma-medical-industry](../../mods/industry/pharma-medical-industry/manifest.json) |
| 饰品包装 | 包材批次验收。按包材采购单号建单，以包材验收凭证号登记分批验收和差异 | [accessories-packaging-industry](../../mods/industry/accessories-packaging-industry/manifest.json) |
| 包装与印刷 | 印件成品交付。按印刷生产单号建单，以成品签收凭证号登记分批验收和差异 | [packaging-printing-industry](../../mods/industry/packaging-printing-industry/manifest.json) |
| 家居与家具制造 | 定制安装件到场核对。按安装配送单号建单，以安装件点收凭证号登记分批验收和差异 | [home-furniture-industry](../../mods/industry/home-furniture-industry/manifest.json) |
| 批发与分销 | 经销商订单签收。按ERP 出货单号建单，以经销商回单号登记分批验收和差异 | [wholesale-distribution-industry](../../mods/industry/wholesale-distribution-industry/manifest.json) |
| 电商与零售 | 包裹履约核销。按平台履约单号建单，分批登记签收及差异；按原单号查分单位数量、未处置差异及凭证（不代表平台或库存已核验） | [ecommerce-retail-industry](../../mods/industry/ecommerce-retail-industry/manifest.json) |
| 连锁零售 | 门店调拨交接。按ERP 调拨单号建单，以门店点收凭证号登记分批验收和差异 | [chain-retail-industry](../../mods/industry/chain-retail-industry/manifest.json) |
| 进出口贸易 | 货代装箱交接。按装箱单编号建单，以货代收货回单号登记分批验收和差异 | [import-export-industry](../../mods/industry/import-export-industry/manifest.json) |
| 供应链与贸易 | 采购到货核对。按ERP 采购订单号建单，以到货验收凭证号登记分批验收和差异 | [supply-chain-trade-industry](../../mods/industry/supply-chain-trade-industry/manifest.json) |
| 汽车销售与服务 | 车辆交付核对。按销售交付单号建单，以车辆移交凭证号登记分批验收和差异 | [automotive-sales-service-industry](../../mods/industry/automotive-sales-service-industry/manifest.json) |
| 农产品流通 | 产地批次到货验收。按发运单号建单，以过磅或验收单号登记分批验收和差异 | [agricultural-products-distribution-industry](../../mods/industry/agricultural-products-distribution-industry/manifest.json) |
| 物流与运输 | 运单交付签收。按托运单号建单，以签收回单号登记分批验收和差异 | [logistics-transport-industry](../../mods/industry/logistics-transport-industry/manifest.json) |
| 仓储与配送 | 波次出库交接。按ERP 出库指令号建单，以复核交接单号登记分批验收和差异 | [warehousing-distribution-industry](../../mods/industry/warehousing-distribution-industry/manifest.json) |
| 建筑与工程施工 | 工程项目、工程进度、施工工单、工程成本记录、施工验收记录 | [construction-engineering-industry](../../mods/industry/construction-engineering-industry/manifest.json) |
| 工程安装与维保 | 设备档案、安装工单、巡检记录、维修工单、设备安装验收 | [installation-maintenance-industry](../../mods/industry/installation-maintenance-industry/manifest.json) |
| 房地产开发 | 房源管理、销售跟进、合同登记（不签署）、回款计划（非入账）、合同归档凭据 | [real-estate-development-industry](../../mods/industry/real-estate-development-industry/manifest.json) |
| 物业与园区运营 | 房产档案、业主关联、物业费计划（非收款）、物业报修、报修验收记录 | [property-management-industry](../../mods/industry/property-management-industry/manifest.json) |
| 装饰装修与设计 | 设计方案、装修预算（估算）、材料需求、装修施工、装修阶段验收 | [interior-design-renovation-industry](../../mods/industry/interior-design-renovation-industry/manifest.json) |
| 建材与家居流通 | 建材规格扩展、报价方案（草稿）、供货项目、配送跟踪（不生成出库）、签收凭据核对 | [building-materials-distribution-industry](../../mods/industry/building-materials-distribution-industry/manifest.json) |
| 软件与信息技术 | 项目、需求、研发、测试、交付。按前序状态处理和查回记录 | [software-information-industry](../../mods/industry/software-information-industry/manifest.json) |
| 人工智能与数据服务 | 模型、算力、数据、任务、成本核算。按前序状态处理和查回记录 | [ai-data-industry](../../mods/industry/ai-data-industry/manifest.json) |
| 互联网与平台服务 | 平台用户、内容、平台交易、平台运营。按前序状态处理和查回记录 | [internet-platform-industry](../../mods/industry/internet-platform-industry/manifest.json) |
| 通信与数字基础设施 | 网络资源、设备、工单、运维。按前序状态处理和查回记录 | [telecom-infrastructure-industry](../../mods/industry/telecom-infrastructure-industry/manifest.json) |
| 文化传媒与内容 | 内容、版权、制作、发行。按前序状态处理和查回记录 | [culture-media-industry](../../mods/industry/culture-media-industry/manifest.json) |
| 广告与创意服务 | 客户关系、策划、素材、投放、效果。按前序状态处理和查回记录 | [advertising-creative-industry](../../mods/industry/advertising-creative-industry/manifest.json) |
| 科研与技术服务 | 课题、实验、成果、知识资产。按前序状态处理和查回记录 | [research-technology-industry](../../mods/industry/research-technology-industry/manifest.json) |
| 企业服务 | 服务委托、交付批次、客户反馈 | [business-services-industry](../../mods/industry/business-services-industry/manifest.json) |
| 咨询与管理服务 | 咨询项目、顾问工时、咨询报告交付 | [management-consulting-industry](../../mods/industry/management-consulting-industry/manifest.json) |
| 财税与会计服务 | 账期服务委托、账期资料核对、服务结果交接 | [accounting-tax-services-industry](../../mods/industry/accounting-tax-services-industry/manifest.json) |
| 法律服务 | 法律服务事项、期限事项、法律文书交付 | [legal-services-industry](../../mods/industry/legal-services-industry/manifest.json) |
| 人力资源服务 | 招聘委托、应聘跟进、甄选结果交接 | [human-resources-services-industry](../../mods/industry/human-resources-services-industry/manifest.json) |
| 金融与保险服务 | 金融保险服务受理、申请材料核对、机构回执交接 | [financial-insurance-services-industry](../../mods/industry/financial-insurance-services-industry/manifest.json) |
| 租赁与资产服务 | 租赁资产、资产租期、交付单、归还验收单 | [asset-rental-services-industry](../../mods/industry/asset-rental-services-industry/manifest.json) |
| 会展与商务活动 | 可预订场地、活动排期、现场服务工单、服务验收记录 | [event-convention-services-industry](../../mods/industry/event-convention-services-industry/manifest.json) |
| 餐饮与门店 | 餐桌档案、订桌单、点餐厨房单（下单、制作、出餐）、翻台交接；未完成厨房单阻止清台，历史无点餐记录沿原流程结案 | [restaurant-dining-industry](../../mods/industry/restaurant-dining-industry/manifest.json) |
| 酒店与住宿 | 客房档案、客房预订、退房查房 | [hotel-accommodation-industry](../../mods/industry/hotel-accommodation-industry/manifest.json) |
| 旅游、体育与娱乐 | 包场场地档案、场地包场预订、场地交还 | [tourism-sports-venue-industry](../../mods/industry/tourism-sports-venue-industry/manifest.json) |
| 居民与生活服务 | 维修班组档案、维修派工单、维修验收 | [resident-repair-industry](../../mods/industry/resident-repair-industry/manifest.json) |
| 美容与健康服务 | 服务技师档案、护理预约、护理交付 | [beauty-wellness-industry](../../mods/industry/beauty-wellness-industry/manifest.json) |
| 家政与社区服务 | 家政人员档案、上门派工单、上门服务签收 | [housekeeping-community-industry](../../mods/industry/housekeeping-community-industry/manifest.json) |
| 医疗与健康服务 | 授权预约档案索引、服务预约、到场或爽约登记 | [healthcare-service-industry](../../mods/industry/healthcare-service-industry/manifest.json) |
| 教育与培训 | 开课索引、课次排期、课次出勤 | [education-training-industry](../../mods/industry/education-training-industry/manifest.json) |
| 养老与护理 | 可用床位、床位占用排期、离床清洁交接 | [eldercare-nursing-industry](../../mods/industry/eldercare-nursing-industry/manifest.json) |
| 社会工作与服务 | 社工活动、活动报名、出勤核验 | [social-work-service-industry](../../mods/industry/social-work-service-industry/manifest.json) |
| 农业与种植 | 采收批次交接。按采收作业单号建单，以称重验收单号登记分批验收和差异 | [agriculture-planting-industry](../../mods/industry/agriculture-planting-industry/manifest.json) |
| 林业、牧业与渔业 | 产出批次收储核对。按收储计划号建单，以过磅回执号登记分批验收和差异 | [forestry-livestock-fisheries-industry](../../mods/industry/forestry-livestock-fisheries-industry/manifest.json) |
| 能源与电力 | 设备到场交接。按项目设备清单号建单，以到场验收单号登记分批验收和差异 | [energy-power-industry](../../mods/industry/energy-power-industry/manifest.json) |
| 环保与水务 | 巡检样品移交。按取样任务号建单，以收样回执号登记分批验收和差异 | [environment-water-industry](../../mods/industry/environment-water-industry/manifest.json) |
| 采矿与资源 | 矿料运输磅单核销。按转运指令号建单，以复磅凭证号登记分批验收和差异 | [mining-resources-industry](../../mods/industry/mining-resources-industry/manifest.json) |
| 政府与公共事业 | 公共项目、项目里程碑费用、里程碑验收 | [government-public-service-industry](../../mods/industry/government-public-service-industry/manifest.json) |
| 协会与社会组织 | 协会活动、活动报名、出勤核验 | [association-social-organization-industry](../../mods/industry/association-social-organization-industry/manifest.json) |
| 园区与产业服务 | 独占园区空间、园区空间占用、退租验收 | [industrial-park-services-industry](../../mods/industry/industrial-park-services-industry/manifest.json) |
| 公共设施运营 | 设施缺陷登记、维修工单、维修复验 | [public-facility-operations-industry](../../mods/industry/public-facility-operations-industry/manifest.json) |

## 复核方法

在仓库的 `xc/` 目录运行以下测试。SQLite、企业会话及局部 HTTP 测试使用隔离的业务数据。前端抽查使用回环 HTTP 和真实 Chromium，包级加载测试则覆盖企业版每一个专属业务入口。

| 检查 | 入口 | 关键结果 |
|---|---|---|
| 63 项映射 | `tests/test_industry_business_catalog.py` | 63 个身份、无重复映射、62 个专业包的 manifest、后端入口与菜单均存在 |
| 27 项交接 | `tests/test_industry_quantity_handovers.py` | 每包跨应用重建读回部分及最终回执。重复编号、凭证重复计量、超收、跨租户写入与并发争用逐项验证 |
| 6 项生活服务 | `tests/test_consumer_service_bookings.py` | 资源占用、相同时刻不同时区冲突、履约凭据、撤销释放及结案 |
| 8 项企业服务 | `tests/test_business_services_industries.py` | 委托、必需子单、报告或成果的交接，另有档期与资源互斥 |
| 6 项建筑地产 | `tests/test_construction_industry_closeouts.py` | 父单和独立履约凭据匹配，子单完成后可结案 |
| 8 项医疗教育及公共组织 | `tests/test_civic_service_workflows.py` | 行政排期冲突、容量、签到、预算累计或设施复验按行业执行 |
| 7 项科技传媒 | `tests/test_deep_mods/test_technology_workspace.py` | 31 类实体、前序记录核验、租户隔离、合法状态变更和实体持久化 |
| 通用 ERP | `tests/test_services/test_purchase_order_commit_receipt.py`、`tests/neuro/test_purchase_approval_receipt.py` | 采购审批、回执、行项目及数量金额回读 |
| 企业前端 | `frontend/src/constants/industryBusinessEntries.test.ts` | 每个专业包所声明的企业菜单能加载实际路由和 Vue 组件 |
| 空企业显式安装 | `tests/test_industry_seed_business_lifecycle.py` | 先安装通用基础，再逐个显式安装 62 个行业包并写入不同单号。全部安装后重新查询早先的记录、核对另一租户隔离；遵守宿主限流 |
| 安装资源 | `scripts/package/stage-industry-seeds.sh enterprise` | 按开户清单准备企业安装资源，另含通用考勤。账号是否安装由运行时处理 |

## 业务结果的范围

27 个数量交接行业可在原差异回执下登记整笔补交签收、退回确认或协商结果，填写独立处置凭证和说明。原验收量、差异量和原因保留；列表显示仍待处置的回执数。处置登记只记录经办人提供的结果。

其余 35 个专业行业可以在含有关联字段的单据列表按完整关联单号查回下游记录，例如从需求项目号查需求，从预订号查交付，从工单号查验收。查询使用本行业配置的关联字段，分页继续限定同一来源。通用 ERP 可从采购订单行查看该单的入库回执，逐页核对入库单号和金额。

工作区保存本企业填写的源单编号、服务结果与回执。交接回执可以记录差异，库存过账、收付款及开票由现有 ERP 办理。合同签署、第三方发布、银行清算、临床操作、外部凭据真实性，以及客户生产环境的使用结果需要各自系统的授权与证据。

同一目录的 63 项覆盖描述的是每个行业至少一条有持久化结果的业务。各行业仍可另有待交付的专业子系统，见相应 manifest。

餐饮点餐厨房单使用原企业授权与原工作区记录存储；菜品编号仅为业务登记，尚不代表已验证 ERP 商品、食材扣减、收银或实际厨房设备出餐。未开始的厨房单可撤销并保留记录；已开始的单据不得以撤销绕过履约门禁。专项回归入口为 `tests/test_consumer_service_bookings.py::test_restaurant_kitchen_orders_gate_table_turnover`。
