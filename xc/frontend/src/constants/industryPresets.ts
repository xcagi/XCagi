/**
 * 跨行业 UI 预设：宿主与 Mod 制作端共用同一套 id（与 manifest.industry.id、/api/system/industry 一致）。
 * 运行时优先 GET /api/system/industry-presets（config/industry_presets.json），本文件为离线 fallback。
 */

import { industryPresetIds, industryPresets } from '@/stores/hostConfig'

export type IndustryQuickButton = { text: string; label: string }

export type IndustryPreset = {
  id: string
  name: string
  scenario: string
  welcomeIntro: string
  welcomeBullets: string[]
  quickButtons: IndustryQuickButton[]
  placeholderNormal: string
  menuLabels: Record<string, string>
  uiLabels: Record<string, string>
}

/** Runtime vocabulary only; account choices come from onboardingIndustryCatalog. */
export const INDUSTRY_PRESET_IDS = ['通用', '饰品包装', '涂料', '批发', '电商', '餐饮', '物流', '酒店', '旅游文体', '生活服务', '美容健康', '家政', '管理端'] as const
const LEGACY_PRESET_IDS = ['考勤'] as const

export const INDUSTRY_PRESETS: Record<string, IndustryPreset> = {
  通用: {
    id: '通用',
    name: '通用',
    scenario: '多行业本地工作台。',
    welcomeIntro: '你好，我是业务助手。',
    welcomeBullets: ['查数据与单据', '导出打印'],
    quickButtons: [
      { text: '帮我查一下常用数据', label: '查数据' },
      { text: '打开客户或单位列表', label: '列表' },
      { text: '今天的业务单据', label: '今日单据' },
      { text: '有哪些需要处理的事项', label: '待办' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '输入需求',
    menuLabels: {},
    uiLabels: {
      entity: '条目',
      model_label: '编号',
      shipment_order: '业务单',
      records: '业务记录',
    },
  },
  饰品包装: {
    id: '饰品包装',
    name: '饰品包装',
    scenario: '饰品与包装制品的产品、订单、库存和标签管理。',
    welcomeIntro: '你好，我是饰品包装助手。',
    welcomeBullets: ['查产品与订单', '管库存与标签'],
    quickButtons: [
      { text: '查看饰品和包装产品', label: '查产品' },
      { text: '今天有哪些订单', label: '订单' },
      { text: '查看库存预警', label: '库存预警' },
      { text: '打印产品包装标签', label: '打印标签' },
      { text: '打开通用考勤模块', label: '考勤' },
    ],
    placeholderNormal: '查饰品、包装产品或订单',
    menuLabels: {
      materials: '原材料仓库',
      products: '饰品包装品管理',
      'materials-list': '包材列表',
      orders: '订单管理',
      'shipment-records': '出货记录',
      customers: '客户管理',
      print: '包装标签打印',
      'printer-list': '打印机列表',
      'template-preview': '标签模板库',
    },
    uiLabels: {
      entity: '饰品包装品',
      model_label: '货号',
      shipment_order: '订单',
      records: '出货记录',
    },
  },
  涂料: {
    id: '涂料',
    name: '涂料/油漆',
    scenario: '涂料化工批发。',
    welcomeIntro: '你好，涂料助手。',
    welcomeBullets: ['查价与客户', '开单打印'],
    quickButtons: [
      { text: '查一下A001的价格', label: '查产品' },
      { text: '有哪些客户？', label: '客户列表' },
      { text: '今天的出货单', label: '出货单' },
      { text: '库存不足的材料', label: '库存预警' },
      { text: '帮我打印A001标签', label: '打印标签' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '查产品',
    menuLabels: {
      materials: '原材料仓库',
      products: '产品管理',
      'materials-list': '原材料列表',
      orders: '出货单管理',
      'shipment-records': '出货记录',
      customers: '客户管理',
      print: '标签打印',
    },
    uiLabels: {
      entity: '产品',
      model_label: '型号',
      shipment_order: '出货单',
      records: '出货记录',
    },
  },
  考勤: {
    id: '考勤',
    name: '考勤/排班',
    scenario: '考勤排班',
    welcomeIntro: '你好，考勤助手。',
    welcomeBullets: ['查员工出勤', '考勤单'],
    quickButtons: [
      { text: '查询工号1001的员工信息', label: '查员工' },
      { text: '研发部今天谁出勤', label: '今日出勤' },
      { text: '生成本月考勤单', label: '考勤单' },
      { text: '登记李四请假半天', label: '请假登记' },
      { text: '打印考勤表', label: '打印考勤' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '查员工',
    menuLabels: {
      materials: '排班资源',
      products: '人员管理',
      'materials-list': '班次列表',
      orders: '考勤单管理',
      'shipment-records': '考勤记录',
      customers: '部门管理',
      print: '考勤表打印',
      'printer-list': '考勤打印机',
      'template-preview': '考勤模板库',
    },
    uiLabels: {
      entity: '员工',
      model_label: '工号',
      shipment_order: '考勤单',
      records: '考勤记录',
    },
  },
  批发: {
    id: '批发',
    name: '批发/分销',
    scenario: '批发分销。',
    welcomeIntro: '你好，批发助手。',
    welcomeBullets: ['查价开单', '库存'],
    quickButtons: [
      { text: '查一下畅销品库存', label: '查库存' },
      { text: '批发客户列表', label: '客户' },
      { text: '今天的批发单', label: '批发单' },
      { text: '低于安全库存的SKU', label: '库存预警' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '查库存',
    menuLabels: {
      products: '商品管理',
      orders: '批发单',
      'shipment-records': '出货记录',
      customers: '客户管理',
      print: '单据打印',
    },
    uiLabels: { entity: '商品', shipment_order: '批发单' },
  },
  电商: {
    id: '电商',
    name: '电商/零售',
    scenario: '电商零售。',
    welcomeIntro: '你好，电商助手。',
    welcomeBullets: ['查 SKU', '待发货'],
    quickButtons: [
      { text: '查 SKU 10001 库存', label: '查商品' },
      { text: '今日待发货订单', label: '待发货' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '查商品',
    menuLabels: {
      products: '商品管理',
      orders: '订单管理',
      'shipment-records': '出货记录',
      customers: '买家管理',
      print: '面单打印',
    },
    uiLabels: { entity: '商品', shipment_order: '订单' },
  },
  餐饮: {
    "id": "餐饮",
    "name": "餐饮与门店",
    "scenario": "餐饮门店的菜品、食材、销售及库存；点餐、桌台、厨房和收银需独立模块。",
    "welcomeIntro": "你好，我是餐饮助手。",
    "welcomeBullets": [
      "查询菜品与食材目录与客户档案",
      "查看销售订单与食材库存"
    ],
    "quickButtons": [
      {
        "text": "查看菜品与食材目录",
        "label": "服务或商品目录"
      },
      {
        "text": "打开客户档案",
        "label": "客户档案"
      },
      {
        "text": "查看今天的销售订单",
        "label": "销售订单"
      },
      {
        "text": "查看食材库存",
        "label": "食材库存"
      }
    ],
    "placeholderNormal": "查询菜品或食材或销售订单",
    "menuLabels": {
      "products": "菜品与食材目录",
      "customers": "客户档案",
      "orders": "销售订单",
      "approval-hub": "业务审批",
      "materials": "食材物料",
      "inventory": "食材库存",
      "purchase": "采购管理",
      "shipment-records": "出货记录",
      "print": "单据打印"
    },
    "uiLabels": {
      "entity": "菜品或食材",
      "model_label": "编号",
      "shipment_order": "销售订单",
      "records": "业务记录"
    }
  },
  酒店: {
    "id": "酒店",
    "name": "酒店与住宿",
    "scenario": "住宿服务目录、客人档案及销售订单；房态、预订、入住和退房需独立模块。",
    "welcomeIntro": "你好，我是酒店助手。",
    "welcomeBullets": [
      "查询住宿服务项目与客人档案",
      "查看销售订单与待审批事项"
    ],
    "quickButtons": [
      {
        "text": "查看住宿服务项目",
        "label": "服务或商品目录"
      },
      {
        "text": "打开客人档案",
        "label": "客人档案"
      },
      {
        "text": "查看今天的销售订单",
        "label": "销售订单"
      }
    ],
    "placeholderNormal": "查询住宿服务项目或销售订单",
    "menuLabels": {
      "products": "住宿服务项目",
      "customers": "客人档案",
      "orders": "销售订单",
      "approval-hub": "业务审批"
    },
    "uiLabels": {
      "entity": "住宿服务项目",
      "model_label": "编号",
      "shipment_order": "销售订单",
      "records": "业务记录"
    }
  },
  旅游文体: {
    "id": "旅游文体",
    "name": "旅游、体育与娱乐",
    "scenario": "文旅文体服务目录、客户及销售订单；门票、活动、场地、会员和预约需独立模块。",
    "welcomeIntro": "你好，我是旅游文体助手。",
    "welcomeBullets": [
      "查询文旅文体服务目录与客户档案",
      "查看销售订单与待审批事项"
    ],
    "quickButtons": [
      {
        "text": "查看文旅文体服务目录",
        "label": "服务或商品目录"
      },
      {
        "text": "打开客户档案",
        "label": "客户档案"
      },
      {
        "text": "查看今天的销售订单",
        "label": "销售订单"
      }
    ],
    "placeholderNormal": "查询文旅文体服务或销售订单",
    "menuLabels": {
      "products": "文旅文体服务目录",
      "customers": "客户档案",
      "orders": "销售订单",
      "approval-hub": "业务审批"
    },
    "uiLabels": {
      "entity": "文旅文体服务",
      "model_label": "编号",
      "shipment_order": "销售订单",
      "records": "业务记录"
    }
  },
  生活服务: {
    "id": "生活服务",
    "name": "居民与生活服务",
    "scenario": "居民服务项目、客户及销售订单；预约、工单、派工、履约和结算需独立模块。",
    "welcomeIntro": "你好，我是生活服务助手。",
    "welcomeBullets": [
      "查询居民服务项目与客户档案",
      "查看销售订单与待审批事项"
    ],
    "quickButtons": [
      {
        "text": "查看居民服务项目",
        "label": "服务或商品目录"
      },
      {
        "text": "打开客户档案",
        "label": "客户档案"
      },
      {
        "text": "查看今天的销售订单",
        "label": "销售订单"
      }
    ],
    "placeholderNormal": "查询居民服务项目或销售订单",
    "menuLabels": {
      "products": "居民服务项目",
      "customers": "客户档案",
      "orders": "销售订单",
      "approval-hub": "业务审批"
    },
    "uiLabels": {
      "entity": "居民服务项目",
      "model_label": "编号",
      "shipment_order": "销售订单",
      "records": "业务记录"
    }
  },
  美容健康: {
    "id": "美容健康",
    "name": "美容与健康服务",
    "scenario": "美容服务目录、客户、销售及耗材库存；预约、会员、次卡和领用需独立模块。",
    "welcomeIntro": "你好，我是美容健康助手。",
    "welcomeBullets": [
      "查询美容服务项目与客户档案",
      "查看销售订单与耗材库存"
    ],
    "quickButtons": [
      {
        "text": "查看美容服务项目",
        "label": "服务或商品目录"
      },
      {
        "text": "打开客户档案",
        "label": "客户档案"
      },
      {
        "text": "查看今天的销售订单",
        "label": "销售订单"
      },
      {
        "text": "查看耗材库存",
        "label": "耗材库存"
      }
    ],
    "placeholderNormal": "查询美容服务项目或销售订单",
    "menuLabels": {
      "products": "美容服务项目",
      "customers": "客户档案",
      "orders": "销售订单",
      "approval-hub": "业务审批",
      "materials": "耗材物料",
      "inventory": "耗材库存",
      "purchase": "耗材采购"
    },
    "uiLabels": {
      "entity": "美容服务项目",
      "model_label": "编号",
      "shipment_order": "销售订单",
      "records": "业务记录"
    }
  },
  家政: {
    "id": "家政",
    "name": "家政与社区服务",
    "scenario": "家政服务目录、客户及销售订单；服务人员、派单、排班、履约和评价需独立模块。",
    "welcomeIntro": "你好，我是家政助手。",
    "welcomeBullets": [
      "查询家政服务项目与客户档案",
      "查看销售订单与待审批事项"
    ],
    "quickButtons": [
      {
        "text": "查看家政服务项目",
        "label": "服务或商品目录"
      },
      {
        "text": "打开客户档案",
        "label": "客户档案"
      },
      {
        "text": "查看今天的销售订单",
        "label": "销售订单"
      }
    ],
    "placeholderNormal": "查询家政服务项目或销售订单",
    "menuLabels": {
      "products": "家政服务项目",
      "customers": "客户档案",
      "orders": "销售订单",
      "approval-hub": "业务审批"
    },
    "uiLabels": {
      "entity": "家政服务项目",
      "model_label": "编号",
      "shipment_order": "销售订单",
      "records": "业务记录"
    }
  },
  物流: {
    id: '物流',
    name: '物流',
    scenario: '物流运单。',
    welcomeIntro: '你好，物流助手。',
    welcomeBullets: ['查运单', '发运'],
    quickButtons: [
      { text: '查在途运单', label: '在途' },
      { text: '今日新建运单', label: '运单' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '查运单',
    menuLabels: {
      products: '货物管理',
      orders: '运单管理',
      customers: '收发方',
      print: '运单打印',
    },
    uiLabels: { entity: '货物', shipment_order: '运单' },
  },
  管理端: {
    id: '管理端',
    name: '平台运维',
    scenario: 'XCAGI 服务器后台运维。',
    welcomeIntro: '你好，平台运维助手。',
    welcomeBullets: ['查看运维总览', '管理服务器功能'],
    quickButtons: [
      { text: '打开服务器后台总览', label: '运维总览' },
      { text: '打开服务器后台总览并查看自动化方针页签', label: '自动化方针（总览内）' },
      { text: '服务器功能模块', label: '功能模块' },
      { text: '员工可视化图谱', label: '员工图谱' },
      { text: '测试预览', label: '测试预览' },
    ],
    placeholderNormal: '输入运维指令',
    menuLabels: {
      chat: '运维对话',
      im: '信息',
      'ai-ecosystem': '智能生态',
      'mod-store': 'AI 市场',
      'employee-workflow': '编制工作台',
      'workflow-visualization': '流程可视化',
      'duty-roster-graph': '员工图谱',
      tools: '运维工具',
    },
    uiLabels: { entity: '对象', model_label: '编号', shipment_order: '任务', records: '运维记录' },
  },
}

/** 已加载的 UI 词表 id（不含退役的考勤行业） */
export function listIndustryPresetIdList(): string[] {
  const apiIds = industryPresetIds.value
  if (apiIds.length > 0) return apiIds.filter(id => !(LEGACY_PRESET_IDS as readonly string[]).includes(id))
  return [...INDUSTRY_PRESET_IDS]
}

export function getIndustryPreset(industryId: string): IndustryPreset {
  const id = String(industryId || '').trim() || '通用'
  const apiMap = industryPresets.value
  if (apiMap[id]) return apiMap[id]
  return INDUSTRY_PRESETS[id] || INDUSTRY_PRESETS['通用']
}

/** 从 Mod manifest.industry 构造可展示的预设（非 8 内置行业也可完整 UI） */
export function industryPresetFromManifest(ind: Record<string, unknown> | null | undefined): IndustryPreset | null {
  if (!ind || typeof ind !== 'object') return null
  const id = String(ind.id || '').trim()
  if (!id) return null
  const existing = getIndustryPreset(id)
  if (existing.id === id && (INDUSTRY_PRESETS[id] || industryPresets.value[id])) {
    return existing
  }
  const name = String(ind.name || id).trim() || id
  const scenario = String(ind.scenario || ind.description || '').trim()
  const uiLabels =
    ind.ui_labels && typeof ind.ui_labels === 'object'
      ? (ind.ui_labels as Record<string, string>)
      : { entity: '条目', shipment_order: '业务单' }
  const menuLabels: Record<string, string> = {}
  const overrides = ind.menu_overrides
  if (Array.isArray(overrides)) {
    for (const row of overrides) {
      if (row && typeof row === 'object') {
        const key = String((row as Record<string, unknown>).key || '').trim()
        const label = String((row as Record<string, unknown>).label || '').trim()
        if (key && label) menuLabels[key] = label
      }
    }
  }
  return {
    id,
    name,
    scenario: scenario || `${name}业务。`,
    welcomeIntro: String(ind.welcome_intro || ind.welcomeIntro || `你好，${name}助手。`),
    welcomeBullets: Array.isArray(ind.welcome_bullets) ? (ind.welcome_bullets as string[]).map(String).slice(0, 2) : ['查数据', '处理单据'],
    quickButtons: Array.isArray(ind.quick_buttons)
      ? (ind.quick_buttons as IndustryQuickButton[])
      : [{ text: '帮我查一下常用数据', label: '查数据' }],
    placeholderNormal: String(ind.placeholder_normal || '输入需求'),
    menuLabels,
    uiLabels,
  }
}

export function listIndustryPresets(): IndustryPreset[] {
  return listIndustryPresetIdList().map((id) => getIndustryPreset(id))
}

export function getIndustryQuickButtons(industryId: string): IndustryQuickButton[] {
  return [...getIndustryPreset(industryId).quickButtons]
}

/** 识别历史会话中的欢迎语（兼容旧版考勤文案） */
export function isIndustryWelcomePlainText(plain: string): boolean {
  const t = String(plain || '').trim()
  if (!t) return false
  if (t.startsWith('您好！我是您的智能考勤助手')) return true
  for (const id of [...listIndustryPresetIdList(), ...LEGACY_PRESET_IDS]) {
    if (t.startsWith(getIndustryPreset(id).welcomeIntro)) return true
  }
  return false
}

export function getIndustryWelcomeMarkdown(industryId: string): string {
  const p = getIndustryPreset(industryId)
  const bullets = p.welcomeBullets
    .slice(0, 2)
    .map((b) => `- ${b}`)
    .join('\n')
  return `${p.welcomeIntro}\n${bullets}\n请说出需求。`
}

export function manifestIndustryFromPreset(presetId: string): Record<string, unknown> {
  const p = getIndustryPreset(presetId)
  return {
    id: p.id,
    name: p.name,
    scenario: p.scenario,
    description: p.scenario,
    units: { primary: '件', primary_label: '数量' },
    product_fields: {
      name: p.uiLabels.entity || '名称',
      model: p.uiLabels.model_label || '编号',
    },
    ui_labels: p.uiLabels,
    menu_overrides: Object.entries(p.menuLabels).map(([key, label]) => ({ key, label })),
  }
}
