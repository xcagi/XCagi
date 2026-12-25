(function () {
  'use strict';

  const CATEGORY_LABELS = {
    customer: '客户与售后',
    office: '办公与文档',
    it: 'IT 与数据',
    manufacturing: '制造与计划',
    quality: '质量与合规',
    supply: '供应链与库存',
    finance: '财务与经营'
  };
  const CATEGORY_ORDER = ['manufacturing', 'quality', 'supply', 'finance', 'office', 'it', 'customer'];

  const INDUSTRY_MAP = {
    '制造业': { key: 'manufacturing', label: '制造业' },
    '通用': { key: 'general', label: '通用' },
    'AI/ERP governance': { key: 'ai-erp', label: 'AI/ERP 治理' }
  };

  const LICENSE_LABELS = {
    personal: '个人版',
    enterprise: '企业版'
  };

  const USAGE_NOTE = '仅为规划参考：按每月 22 个工作日、每份文档 1.8 万输入 + 3000 输出 tokens、每轮对话 5000 输入 + 500 输出 tokens、20% 重试与记忆开销，以及 deepseek-chat/deepseek-reasoner 7:3 路由的官方列表价估算。它不是购买价格；条目采用买断授权，实际价格以市场条目为准。';

  function categoryFor(pkgId) {
    if (pkgId === 'xc-smart-accountant') return 'finance';
    if (['ecommerce-after-sales-agent', 'enterprise-knowledge-qa', 'complaint-rootcause'].includes(pkgId)) return 'customer';
    if (/^(ppt|excel|csv|pdf|word)-/.test(pkgId) || ['archive-clerk', 'policy-reviser', 'meeting-minutes-writer', 'training-material-writer', 'management-review-writer'].includes(pkgId)) return 'office';
    if (['alert-summarizer', 'api-log-analyst', 'report-automator', 'data-quality-inspector', 'iiot-onboarding', 'erp-reconciler', 'mes-data-validator', 'data-dictionary', 'metric-dictionary', 'autonomy-gap-analyst'].includes(pkgId)) return 'it';
    if (/(supplier|contract-clause|procurement|inventory|slow-moving|safety-stock|cycle-count|customs|transport|shipment|barcode|pick-path|slotting|arrival|rfq|mrp-demand|material-price)/.test(pkgId)) return 'supply';
    if (/(quality|defect|cpk|spc|fai|iqc|8d|sop|process-card|routing|bom|drawing|ecn|material-substitution|patrol|qms|iso9001|iso14001|iatf|nonconformity|management-review|customer-audit|regulation|hazmat|incident|emergency|safety|jsa|hazard)/.test(pkgId)) return 'quality';
    if (/(cashflow|budget|margin|labor-productivity|scrap-loss|product-cost|cost-variance|standard-cost|carbon|energy|emission|ops-daily-report|team-performance)/.test(pkgId)) return 'finance';
    return 'manufacturing';
  }

  function industryFor(raw) {
    const mapped = INDUSTRY_MAP[raw];
    if (mapped) return mapped;
    const slug = String(raw || '其他').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)/g, '');
    return { key: `other-${slug || 'other'}`, label: raw || '其他' };
  }

  function hashString(value) {
    let hash = 0;
    for (let i = 0; i < value.length; i += 1) {
      hash = ((hash << 5) - hash + value.charCodeAt(i)) | 0;
    }
    return Math.abs(hash);
  }

  function avatarFor(seed) {
    const number = (hashString(seed) % 100) + 1;
    return `assets/zh-market/avatars/avatar-${String(number).padStart(3, '0')}.jpg`;
  }

  const WORKLOAD_PROFILES = {
    documents: { docs: 50, chats: 10 },
    support: { docs: 12, chats: 45 },
    knowledge: { docs: 15, chats: 50 },
    customer: { docs: 15, chats: 40 },
    office: { docs: 40, chats: 20 },
    it: { docs: 20, chats: 30 },
    finance: { docs: 30, chats: 20 },
    supply: { docs: 25, chats: 18 },
    quality: { docs: 28, chats: 15 },
    manufacturing: { docs: 22, chats: 18 }
  };

  const USAGE_ASSUMPTIONS = {
    workdaysPerMonth: 22,
    overheadFactor: 1.2,
    docInputTokens: 18000,
    docOutputTokens: 3000,
    chatInputTokens: 5000,
    chatOutputTokens: 500,
    blendedInputCnyPerM: 1.9,
    blendedOutputCnyPerM: 6.2,
    usdToCny: 7.2
  };

  function workloadProfileFor(pkgId) {
    if (/^(ppt|excel|csv|pdf|word)-/.test(pkgId)) return WORKLOAD_PROFILES.documents;
    if (pkgId === 'ecommerce-after-sales-agent') return WORKLOAD_PROFILES.support;
    if (pkgId === 'enterprise-knowledge-qa') return WORKLOAD_PROFILES.knowledge;
    return WORKLOAD_PROFILES[categoryFor(pkgId)] || WORKLOAD_PROFILES.manufacturing;
  }

  function millionLabel(tokens) {
    return `${(tokens / 1e6).toFixed(1)}M`;
  }

  function estimateUsage(pkgId) {
    const profile = workloadProfileFor(pkgId);
    const a = USAGE_ASSUMPTIONS;
    const days = a.workdaysPerMonth * a.overheadFactor;
    const monthlyInput = (profile.docs * a.docInputTokens + profile.chats * a.chatInputTokens) * days;
    const monthlyOutput = (profile.docs * a.docOutputTokens + profile.chats * a.chatOutputTokens) * days;
    const monthlyTokens = monthlyInput + monthlyOutput;
    const costCny = (monthlyInput / 1e6) * a.blendedInputCnyPerM + (monthlyOutput / 1e6) * a.blendedOutputCnyPerM;
    const costUsd = costCny / a.usdToCny;
    return {
      docsPerDay: profile.docs,
      chatsPerDay: profile.chats,
      tokensPerMonth: Math.round(monthlyTokens),
      tokensLabel: millionLabel(monthlyTokens),
      inputTokensLabel: millionLabel(monthlyInput),
      outputTokensLabel: millionLabel(monthlyOutput),
      costUsd: Math.round(costUsd * 10) / 10,
      costUsdLabel: `$${costUsd.toFixed(1)}`,
      costCny: Math.round(costCny * 10) / 10,
      costCnyLabel: `¥${costCny.toFixed(1)}`
    };
  }

  function normalizeItem(raw) {
    const pkgId = String(raw.pkg_id || raw.pkgId || '');
    const id = String(raw.id != null ? raw.id : pkgId);
    const price = Number(raw.price || 0);
    const industry = industryFor(raw.industry);
    const licenseKey = raw.security_level === 'enterprise' || raw.license_scope_label === '企业级' ? 'enterprise' : 'personal';
    const title = String(raw.name || pkgId);
    return {
      id,
      pkgId,
      title,
      originalName: title,
      summary: String(raw.description || ''),
      originalDescription: String(raw.description || ''),
      avatar: avatarFor(pkgId),
      category: categoryFor(pkgId),
      categoryLabel: CATEGORY_LABELS[categoryFor(pkgId)],
      version: String(raw.version || ''),
      price,
      priceKey: price > 0 ? 'paid' : 'free',
      priceLabel: price > 0 ? `¥${price}` : '免费',
      industryKey: industry.key,
      industryLabel: industry.label,
      licenseKey,
      licenseLabel: LICENSE_LABELS[licenseKey],
      approved: raw.compliance_status ? raw.compliance_status === 'approved' : true,
      estimate: estimateUsage(pkgId)
    };
  }

  window.XCAGICatalog = {
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    LICENSE_LABELS,
    USAGE_NOTE,
    categoryFor,
    industryFor,
    hashString,
    avatarFor,
    estimateUsage,
    normalizeItem
  };
})();
