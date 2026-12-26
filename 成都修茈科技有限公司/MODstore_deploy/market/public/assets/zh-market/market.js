/* XCAGI 中文 AI 员工市场 — 实时目录数据接入 */
(function () {
  'use strict';

  const CORE_SRC = 'assets/zh-market/catalog-core.js?v=20261224-loading1';
  const REQUEST_TIMEOUT_MS = 15000;

  function showBootError(message) {
    const loading = document.getElementById('loadingState');
    const error = document.getElementById('errorState');
    const grid = document.getElementById('employeeGrid');
    const count = document.getElementById('resultCount');
    if (loading) loading.hidden = true;
    if (grid) grid.hidden = true;
    if (error) error.hidden = false;
    const msg = document.getElementById('errorMessage');
    if (msg) msg.textContent = message;
    if (count) count.textContent = '实时目录暂不可用';
    const retry = document.getElementById('retryCatalog');
    if (retry) retry.onclick = function () { window.location.reload(); };
  }

  function boot() {
    const core = window.XCAGICatalog;
    if (!core) {
      showBootError('市场模块未能加载，请刷新页面重试。');
      return;
    }
    try {
      startMarket(core);
    } catch (error) {
      showBootError('实时目录未能启动，请刷新页面或联系我们的团队。');
    }
  }

  function startMarket(core) {
  const CATEGORY_LABELS = core.CATEGORY_LABELS;
  const CATEGORY_ORDER = core.CATEGORY_ORDER;
  const LICENSE_LABELS = core.LICENSE_LABELS;
  const USAGE_NOTE = core.USAGE_NOTE;
  const normalizeItem = core.normalizeItem;

  function readCookie(name) {
    const prefix = name + '=';
    const item = document.cookie.split('; ').find(function (part) { return part.indexOf(prefix) === 0; });
    return item ? decodeURIComponent(item.slice(prefix.length)) : '';
  }

  function fetchJson(url, timeoutMs, extraOptions) {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller ? window.setTimeout(function () { controller.abort(); }, timeoutMs || REQUEST_TIMEOUT_MS) : null;
    const options = Object.assign({ cache: 'no-store' }, extraOptions || {});
    options.headers = Object.assign({ Accept: 'application/json' }, (extraOptions && extraOptions.headers) || {});
    if (controller) options.signal = controller.signal;
    return fetch(url, options)
      .then(function (response) {
        if (timer) window.clearTimeout(timer);
        if (!response.ok) {
          return response.json().catch(function () { return null; }).then(function (payload) {
            const detail = payload && typeof payload.detail === 'string' ? payload.detail : '';
            throw new Error(detail || ('请求失败（' + response.status + '）'));
          });
        }
        return response.json();
      })
      .catch(function (error) {
        if (timer) window.clearTimeout(timer);
        if (error && error.name === 'AbortError') throw new Error('请求超时，请稍后重试。');
        throw error;
      });
  }

  const SUPPORT_EMAIL = 'support@xiu-ci.com';
  const SHORTLIST_KEY = 'xcagi-zh-shortlist-v2';
  const PAGE_SIZE = 12;
  const API_BASE = '';
  const MAX_LIMIT = 200;
  const EXCLUDED_PKG_IDS = new Set(['xcagi-host-foundation-employee']);

  function loadShortlist() {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(SHORTLIST_KEY) || '[]');
      return new Set(Array.isArray(parsed) ? parsed : []);
    } catch (error) {
      return new Set();
    }
  }

  function saveShortlist() {
    try {
      window.localStorage.setItem(SHORTLIST_KEY, JSON.stringify(Array.from(state.shortlist)));
    } catch (error) {
      /* Storage can be unavailable in private or local-file contexts. */
    }
  }

  const state = {
    items: [],
    loading: true,
    error: null,
    category: 'all',
    query: '',
    price: new Set(),
    industry: new Set(),
    license: new Set(),
    shortlistOnly: false,
    sort: 'recommended',
    visible: PAGE_SIZE,
    shortlist: loadShortlist(),
    activeProfile: null,
    detailCache: {},
    lastFocus: null
  };

  const el = (id) => document.getElementById(id);

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function icon(name, size) {
    const s = size || 14;
    const attrs = `width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"`;
    if (name === 'shield') return `<svg ${attrs}><path d="M12 3l7 3v5c0 4.6-2.8 8.1-7 10-4.2-1.9-7-5.4-7-10V6l7-3z"/><path d="M9.5 12l1.8 1.8 3.4-3.4"/></svg>`;
    if (name === 'bookmark') return `<svg ${attrs}><path d="M6 4.5A1.5 1.5 0 017.5 3h9A1.5 1.5 0 0118 4.5V21l-6-3.8L6 21V4.5z"/></svg>`;
    if (name === 'close') return `<svg ${attrs}><path d="M6 6l12 12M18 6L6 18"/></svg>`;
    if (name === 'external') return `<svg ${attrs}><path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v4a2 2 0 01-2 2H6a2 2 0 01-2-2V8a2 2 0 012-2h4"/></svg>`;
    return '';
  }

  function mailto(subject, body) {
    return `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
  }

  function listingUrl(item) {
    return `/market/#employees`;
  }

  function customMailto() {
    const subject = '定制 AI 员工需求';
    const body = "你好，XCAGI 团队：\n\n我希望 AI 员工处理以下工作：\n\n公司：\n流程：\n涉及的系统/工具：\n计划时间：\n";
    return mailto(subject, body);
  }

  function loadCatalog(attempt) {
    const tryNumber = attempt || 0;
    state.loading = true;
    state.error = null;
    renderState();
    const url = `${API_BASE}/api/market/catalog?limit=${MAX_LIMIT}&offset=0&artifact=employee_pack`;
    fetchJson(url, REQUEST_TIMEOUT_MS)
      .then((payload) => {
        const rawItems = payload && Array.isArray(payload.items) ? payload.items : [];
        state.items = rawItems
          .filter((raw) => !EXCLUDED_PKG_IDS.has(String(raw.pkg_id || '')))
          .map(normalizeItem);
        state.loading = false;
        state.error = null;
        renderAll();
        renderHero();
      })
      .catch((error) => {
        if (tryNumber < 1) {
          const count = el('resultCount');
          if (count) count.textContent = '正在重试实时目录…';
          window.setTimeout(() => loadCatalog(tryNumber + 1), 600);
          return;
        }
        state.loading = false;
        state.error = error && error.message ? error.message : '无法连接市场目录。';
        state.items = [];
        renderAll();
        renderHero();
      });
  }

  function filteredItems() {
    const tokens = state.query.toLowerCase().trim().split(/\s+/).filter(Boolean);
    const list = state.items.filter((item) => {
      if (state.category !== 'all' && item.category !== state.category) return false;
      if (state.price.size && !state.price.has(item.priceKey)) return false;
      if (state.industry.size && !state.industry.has(item.industryKey)) return false;
      if (state.license.size && !state.license.has(item.licenseKey)) return false;
      if (state.shortlistOnly && !state.shortlist.has(item.id)) return false;
      if (tokens.length) {
        const haystack = [
          item.title,
          item.originalName,
          item.pkgId,
          item.summary,
          item.originalDescription,
          item.categoryLabel,
          item.industryLabel,
          item.licenseLabel
        ].join(' ').toLowerCase();
        if (!tokens.every((token) => haystack.includes(token))) return false;
      }
      return true;
    });

    if (state.sort === 'name') {
      list.sort((a, b) => a.title.localeCompare(b.title));
    } else if (state.sort === 'category') {
      list.sort((a, b) => CATEGORY_ORDER.indexOf(a.category) - CATEGORY_ORDER.indexOf(b.category) || a.title.localeCompare(b.title));
    }
    return list;
  }

  function countBy(items, getter) {
    const counts = {};
    items.forEach((item) => {
      const key = getter(item);
      counts[key] = (counts[key] || 0) + 1;
    });
    return counts;
  }

  function renderCategoryFilters() {
    const host = el('categoryFilters');
    if (!host) return;
    const counts = countBy(state.items, (item) => item.category);
    const rows = [{ key: 'all', label: '全部岗位族', count: state.items.length }].concat(
      CATEGORY_ORDER.filter((key) => counts[key]).map((key) => ({ key, label: CATEGORY_LABELS[key], count: counts[key] }))
    );
    host.innerHTML = rows.map((row) => `
      <button type="button" class="role-btn${state.category === row.key ? ' is-active' : ''}" data-category="${row.key}" aria-pressed="${state.category === row.key}">
        <span>${esc(row.label)}</span><em>${row.count}</em>
      </button>`).join('');
  }

  function checkGroupHtml(facet, options) {
    return options.map((option) => `
      <label class="check-row">
        <input type="checkbox" data-facet="${facet}" value="${esc(option.value)}"${state[facet].has(option.value) ? ' checked' : ''} />
        <span class="check-ui"></span>
        <span>${esc(option.label)}</span>
        <em>${option.count}</em>
      </label>`).join('');
  }

  function renderFacetFilters() {
    const priceHost = el('priceFilters');
    const industryHost = el('industryFilters');
    const licenseHost = el('licenseFilters');
    if (!priceHost || !industryHost || !licenseHost) return;
    const priceCounts = countBy(state.items, (item) => item.priceKey);
    priceHost.innerHTML = checkGroupHtml('price', [
      { value: 'free', label: '免费', count: priceCounts.free || 0 },
      { value: 'paid', label: '付费', count: priceCounts.paid || 0 }
    ]);
    const industryMap = new Map();
    state.items.forEach((item) => {
      if (!industryMap.has(item.industryKey)) industryMap.set(item.industryKey, { value: item.industryKey, label: item.industryLabel, count: 0 });
      industryMap.get(item.industryKey).count += 1;
    });
    industryHost.innerHTML = checkGroupHtml('industry', Array.from(industryMap.values()).sort((a, b) => b.count - a.count));
    const licenseCounts = countBy(state.items, (item) => item.licenseKey);
    licenseHost.innerHTML = checkGroupHtml('license', [
      { value: 'personal', label: '个人版', count: licenseCounts.personal || 0 },
      { value: 'enterprise', label: '企业版', count: licenseCounts.enterprise || 0 }
    ]);
  }

  function renderSidebar() {
    renderCategoryFilters();
    renderFacetFilters();
    const shortlistBox = el('shortlistOnly');
    if (shortlistBox) shortlistBox.checked = state.shortlistOnly;
    const countHost = el('countShortlist');
    if (countHost) countHost.textContent = state.shortlist.size;
  }

  function activeChips() {
    const chips = [];
    if (state.query) chips.push({ facet: 'query', value: '', label: `Search: “${state.query}”` });
    if (state.category !== 'all') chips.push({ facet: 'category', value: state.category, label: CATEGORY_LABELS[state.category] });
    state.price.forEach((value) => chips.push({ facet: 'price', value, label: value === 'free' ? '免费' : '付费' }));
    state.industry.forEach((value) => {
      const item = state.items.find((entry) => entry.industryKey === value);
      chips.push({ facet: 'industry', value, label: item ? item.industryLabel : value });
    });
    state.license.forEach((value) => chips.push({ facet: 'license', value, label: LICENSE_LABELS[value] || value }));
    if (state.shortlistOnly) chips.push({ facet: 'shortlist', value: '', label: '仅看已收藏' });
    return chips;
  }

  function cardTemplate(item) {
    const saved = state.shortlist.has(item.id);
    return `
      <article class="emp-card" data-id="${esc(item.id)}" tabindex="0" aria-label="${esc(item.title)}, ${esc(item.categoryLabel)}">
        <div class="emp-top">
          <img class="emp-avatar" src="${item.avatar}" width="56" height="56" loading="lazy" alt="" />
          <div class="emp-ident">
            <h3 class="emp-name">${esc(item.title)}</h3>
            <p class="emp-role">${esc(item.originalName)}</p>
            <span class="status-pill status-pill--live">已审核</span>
          </div>
        </div>
        <p class="emp-outcome">${esc(item.summary)}</p>
        <div class="emp-tags">
          <span class="tag">${esc(item.categoryLabel)}</span>
          <span class="tag">v${esc(item.version)}</span>
          <span class="tag">${esc(item.licenseLabel)}</span>
        </div>
        <div class="emp-estimate">
          <strong>≈ ${esc(item.estimate.tokensLabel)} tokens / 月</strong>
          <span>参考 ${esc(item.estimate.costUsdLabel)}/月* · 买断授权</span>
        </div>
        <div class="guardrail">${icon('shield', 13)}<span>${esc(item.industryLabel)} · 条目价格：${esc(item.priceLabel)} · 实时条目 #${esc(item.id)}</span></div>
        <div class="emp-footer">
          <button type="button" class="btn btn-primary" data-action="details">查看详情</button>
          <a class="btn btn-secondary" href="/download">下载安装 ${icon('external', 11)}</a>
          <button type="button" class="emp-save${saved ? ' is-saved' : ''}" data-action="save" aria-label="${saved ? '取消收藏' : '收藏'} ${esc(item.title)}" aria-pressed="${saved}">
            ${icon('bookmark', 14)}
          </button>
        </div>
      </article>`;
  }

  function renderState() {
    const grid = el('employeeGrid');
    const loading = el('loadingState');
    const error = el('errorState');
    const empty = el('emptyState');
    const loadMore = el('loadMore');
    const count = el('resultCount');
    if (!grid) return;
    if (state.loading) {
      grid.innerHTML = '';
      grid.hidden = true;
      if (loading) loading.hidden = false;
      if (error) error.hidden = true;
      if (empty) empty.hidden = true;
      if (loadMore) loadMore.hidden = true;
      if (count) count.textContent = '正在加载实时 AI 员工…';
      return;
    }
    if (state.error) {
      grid.innerHTML = '';
      grid.hidden = true;
      if (loading) loading.hidden = true;
      if (error) error.hidden = false;
      if (empty) empty.hidden = true;
      if (loadMore) loadMore.hidden = true;
      if (count) count.textContent = '实时目录暂不可用';
      const message = el('errorMessage');
      if (message) message.textContent = state.error;
      return;
    }
    if (loading) loading.hidden = true;
    if (error) error.hidden = true;
  }

  function renderCards() {
    renderState();
    if (state.loading || state.error) return;
    const list = filteredItems();
    const grid = el('employeeGrid');
    const empty = el('emptyState');
    const loadMore = el('loadMore');
    const count = el('resultCount');
    const shown = list.slice(0, state.visible);
    grid.innerHTML = shown.map(cardTemplate).join('');
    grid.hidden = list.length === 0;
    empty.hidden = list.length !== 0;
    count.textContent = list.length === 0
      ? '没有匹配的 AI 员工'
      : `已展示 ${Math.min(state.visible, list.length)} / ${list.length} 个 AI 员工`;
    const remaining = list.length - state.visible;
    loadMore.hidden = remaining <= 0;
    if (remaining > 0) {
      loadMore.textContent = `加载更多 ${Math.min(PAGE_SIZE, remaining)} 个 AI 员工`;
    }

    const chipsHost = el('activeChips');
    chipsHost.innerHTML = activeChips().map((chip) => `
      <span class="filter-chip">
        ${esc(chip.label)}
        <button type="button" data-clear="${chip.facet}" data-value="${esc(chip.value)}" aria-label="Remove filter ${esc(chip.label)}">×</button>
      </span>`).join('');

    const shortlistCount = state.shortlist.size;
    const countHost = el('countShortlist');
    if (countHost) countHost.textContent = shortlistCount;
    const navCount = el('shortlistNavCount');
    if (navCount) navCount.textContent = shortlistCount;
  }

  function renderAll() {
    renderSidebar();
    renderCards();
    const note = el('catalogNote');
    if (note) {
      if (state.loading) note.textContent = '正在加载实时目录…';
      else if (state.error) note.textContent = '实时目录暂不可用';
      else note.textContent = `实时目录 · ${state.items.length} 个已审核 AI 员工`;
    }
  }

  function renderHero() {
    const host = el('heroRoster');
    if (!host) return;
    if (state.loading) {
      host.innerHTML = '<div class="board-empty">正在加载实时条目…</div>';
      return;
    }
    if (state.error || state.items.length === 0) {
      host.innerHTML = '<div class="board-empty">实时目录暂时不可用。</div>';
      return;
    }
    const picks = state.items.slice(0, 3);
    host.innerHTML = picks.map((item) => `
      <div class="board-row">
        <img src="${item.avatar}" width="52" height="52" alt="" />
        <div>
          <strong title="${esc(item.title)}">${esc(item.title)}</strong>
          <small>${esc(item.categoryLabel)} · v${esc(item.version)}</small>
        </div>
        <span class="board-state" title="每月算力参考估算，非购买价格">参考 ${esc(item.estimate.costUsdLabel)}/月</span>
      </div>`).join('');

    const floatAvatar = el('floatAvatar');
    const floatTitle = el('floatTitle');
    const floatMeta = el('floatMeta');
    const featured = picks[0];
    if (floatAvatar) floatAvatar.src = featured.avatar;
    if (floatTitle) floatTitle.textContent = featured.title;
    if (floatMeta) floatMeta.textContent = `${featured.categoryLabel} · v${featured.version} · 参考 ${featured.estimate.costUsdLabel}/月`;

    const statListings = el('statListings');
    const statCategories = el('statCategories');
    const statReviewed = el('statReviewed');
    if (statListings) statListings.textContent = String(state.items.length);
    if (statCategories) statCategories.textContent = String(new Set(state.items.map((item) => item.category)).size);
    if (statReviewed) statReviewed.textContent = String(state.items.filter((item) => item.approved).length);
  }

  function toast(message) {
    const node = el('toast');
    if (!node) return;
    node.textContent = message;
    node.hidden = false;
    window.clearTimeout(toast.timer);
    requestAnimationFrame(() => node.classList.add('is-open'));
    toast.timer = window.setTimeout(() => {
      node.classList.remove('is-open');
      window.setTimeout(() => { node.hidden = true; }, 200);
    }, 1900);
  }

  function updateShortlist(item, button) {
    if (!item) return;
    const saved = state.shortlist.has(item.id);
    if (saved) state.shortlist.delete(item.id);
    else state.shortlist.add(item.id);
    saveShortlist();
    renderCards();
    if (button) {
      const nowSaved = state.shortlist.has(item.id);
      button.classList.toggle('is-saved', nowSaved);
      button.setAttribute('aria-pressed', String(nowSaved));
    }
    if (state.activeProfile && state.activeProfile.id === item.id) {
      const drawerSave = document.querySelector('#drawerContent [data-save]');
      if (drawerSave) {
        const nowSaved = state.shortlist.has(item.id);
        drawerSave.classList.toggle('is-saved', nowSaved);
        drawerSave.setAttribute('aria-pressed', String(nowSaved));
        drawerSave.textContent = nowSaved ? '已收藏' : '收藏';
      }
    }
    toast(`${saved ? '已取消收藏' : '已收藏'} ${item.title}`);
  }

  /* ---------- Live listing detail drawer ---------- */
  function drawerTemplate(item) {
    const saved = state.shortlist.has(item.id);
    return `
      <div class="drawer-topbar">
        <span class="drawer-kicker">实时条目 #${esc(item.id)} · XCAGI 目录</span>
        <button type="button" class="icon-btn drawer-close" aria-label="关闭条目">${icon('close', 16)}</button>
      </div>
      <header class="drawer-head">
        <div class="drawer-profile">
          <img class="drawer-avatar" src="${item.avatar}" width="96" height="96" alt="" />
          <div>
            <span class="status-pill status-pill--live">已审核条目</span>
            <h2 id="drawerTitle">${esc(item.title)}</h2>
            <p class="drawer-role">${esc(item.originalName)} · ${esc(item.pkgId)}</p>
            <p class="drawer-id">v${esc(item.version)} · ${esc(item.licenseLabel)}授权 · ${esc(item.priceLabel)}</p>
          </div>
        </div>
        <p class="drawer-outcome">${esc(item.summary)}</p>
        <div class="drawer-actions">
          <a class="btn btn-primary" href="/download">下载 XCAGI 客户端 ${icon('external', 12)}</a>
          <button type="button" class="btn btn-secondary" data-trial="${esc(item.id)}">在线咨询</button>
          <button type="button" class="btn btn-secondary${saved ? ' is-saved' : ''}" data-save="${esc(item.id)}" aria-pressed="${saved}">${saved ? '已收藏' : '收藏'}</button>
        </div>
        <p class="drawer-note">本页实时读取 XCAGI 公开市场目录；安装与结算在 XCAGI 工作区内完成。</p>
      </header>
      <div id="detailExtras">
        <section class="drawer-section"><p class="drawer-note">正在加载条目详情…</p></section>
      </div>`;
  }

  function detailExtrasTemplate(item, detail) {
    const capabilities = Array.isArray(detail.capabilities)
      ? detail.capabilities.map((entry) => entry && entry.label).filter(Boolean)
      : [];
    const author = detail.author && typeof detail.author === 'object' ? detail.author : {};
    const installs = Number(detail.install_count || 0);
    const saves = Number(detail.favorite_count || 0);
    const reviewCount = Number(detail.creator_stats && detail.creator_stats.review_count || 0);
    const rating = detail.creator_stats ? Number(detail.creator_stats.average_rating || 0) : 0;
    const reviewLine = reviewCount > 0
      ? `<div><dt>评分</dt><dd>${rating ? `${rating.toFixed(1)} / 5` : '暂无评分'} · ${reviewCount} 条评价</dd></div>`
      : '';
    return `
      <section class="drawer-section">
        <h3>每月用量估算</h3>
        <dl class="access-list">
          <div><dt>典型工作量</dt><dd>约 ${esc(item.estimate.docsPerDay)} 份文档 + ${esc(item.estimate.chatsPerDay)} 轮对话 / 天</dd></div>
          <div><dt>每月 Tokens</dt><dd>约 ${esc(item.estimate.tokensLabel)}（输入 ${esc(item.estimate.inputTokensLabel)} + 输出 ${esc(item.estimate.outputTokensLabel)}）</dd></div>
          <div><dt>参考算力成本</dt><dd>约 ${esc(item.estimate.costUsdLabel)}/月（约 ${esc(item.estimate.costCnyLabel)}/月）</dd></div>
          <div><dt>购买方式</dt><dd>买断授权 — 一次性购买；参考成本不会按月扣费</dd></div>
        </dl>
        <p class="drawer-note">${esc(USAGE_NOTE)}</p>
      </section>
      <section class="drawer-section">
        <h3>包含能力</h3>
        ${capabilities.length
          ? `<div class="capability-list" lang="zh-CN">${capabilities.map((label) => `<span class="capability-chip">${esc(label)}</span>`).join('')}</div>
             <p class="drawer-note">能力标签按发布者原始语言展示。</p>`
          : '<p class="drawer-note">该条目未发布能力标签。</p>'}
      </section>
      <section class="drawer-section">
        <h3>发布者与条目信息</h3>
        <dl class="access-list">
          <div><dt>发布者</dt><dd>${esc(author.username || 'XCAGI 市场发布者')}</dd></div>
          <div><dt>授权</dt><dd>${esc(item.licenseLabel)}</dd></div>
          <div><dt>审核</dt><dd>${esc(detail.compliance_status === 'approved' || !detail.compliance_status ? '已审核' : detail.compliance_status)} · ${esc(item.licenseKey === 'enterprise' ? '企业版' : '个人版')}</dd></div>
          <div><dt>安装次数</dt><dd>${installs}</dd></div>
          <div><dt>收藏次数</dt><dd>${saves}</dd></div>
          ${reviewLine}
        </dl>
        <p class="drawer-note">以上数据由公开市场目录接口实时返回。</p>
      </section>`;
  }

  function loadDetail(item) {
    const host = () => el('detailExtras');
    if (state.detailCache[item.id]) {
      const node = host();
      if (node) node.innerHTML = detailExtrasTemplate(item, state.detailCache[item.id]);
      return;
    }
    fetchJson(`${API_BASE}/api/market/catalog/${encodeURIComponent(item.id)}`, REQUEST_TIMEOUT_MS)
      .then((detail) => {
        state.detailCache[item.id] = detail;
        if (state.activeProfile && state.activeProfile.id === item.id) {
          const node = host();
          if (node) node.innerHTML = detailExtrasTemplate(item, detail);
        }
      })
      .catch(() => {
        if (state.activeProfile && state.activeProfile.id === item.id) {
          const node = host();
          if (node) node.innerHTML = `<section class="drawer-section"><p class="drawer-note">条目详情暂时无法加载，请稍后重试。</p></section>`;
        }
      });
  }

  function openOverlay() {
    el('overlay').hidden = false;
    document.body.classList.add('no-scroll');
  }

  function maybeHideOverlay() {
    const drawer = el('profileDrawer');
    if (drawer.hidden) {
      el('overlay').hidden = true;
      document.body.classList.remove('no-scroll');
    }
  }

  function openDrawer(item, restoreFocus) {
    state.activeProfile = item;
    if (restoreFocus !== false) state.lastFocus = document.activeElement;
    const drawer = el('profileDrawer');
    el('drawerContent').innerHTML = drawerTemplate(item);
    drawer.hidden = false;
    openOverlay();
    requestAnimationFrame(() => drawer.classList.add('is-open'));
    const closeBtn = drawer.querySelector('.drawer-close');
    if (closeBtn) closeBtn.focus({ preventScroll: true });
    loadDetail(item);
  }

  function closeDrawer(restoreFocus) {
    const drawer = el('profileDrawer');
    if (!drawer || drawer.hidden) return;
    drawer.classList.remove('is-open');
    window.setTimeout(() => {
      drawer.hidden = true;
      state.activeProfile = null;
      maybeHideOverlay();
    }, 220);
    if (restoreFocus !== false && state.lastFocus && typeof state.lastFocus.focus === 'function') {
      state.lastFocus.focus({ preventScroll: true });
    }
  }

  /* ---------- Online consultation trial chat ---------- */
  const TRIAL_MAX_FILE_BYTES = 2 * 1024 * 1024;
  const TRIAL_EXTENSIONS = ['.txt', '.md', '.json', '.csv', '.pdf', '.docx', '.xlsx'];
  const trialState = { item: null, messages: [], file: null, busy: false, lastFocus: null };

  function trialThread() { return el('trialThread'); }

  function scrollTrialThread() {
    const thread = trialThread();
    if (thread) thread.scrollTop = thread.scrollHeight;
  }

  function renderTrialMessages() {
    const thread = trialThread();
    if (!thread) return;
    const rows = trialState.messages.map((message) => {
      if (message.role === 'system') {
        return `<div class="trial-msg trial-msg--system">${esc(message.content)}</div>`;
      }
      const fileLine = message.fileName
        ? `<span class="trial-msg__file">附件：${esc(message.fileName)}</span>`
        : '';
      if (message.role === 'user') {
        return `<div class="trial-msg trial-msg--user">${esc(message.content)}${fileLine}</div>`;
      }
      const markdown = window.XCAGIMarkdown;
      const body = markdown && typeof markdown.render === 'function'
        ? markdown.render(message.content)
        : `<span class="trial-plain">${esc(message.content)}</span>`;
      return `<div class="trial-msg trial-msg--assistant">${body}${fileLine}</div>`;
    });
    if (trialState.busy) {
      rows.push('<div class="trial-msg trial-msg--assistant trial-msg--typing" aria-label="正在思考"><span class="trial-typing-dot"></span><span class="trial-typing-dot"></span><span class="trial-typing-dot"></span></div>');
    }
    thread.innerHTML = rows.join('');
    window.XCAGIMarkdown?.bindCopyButtons?.(thread);
    scrollTrialThread();
  }

  function openTrial(item) {
    if (!item) return;
    trialState.item = item;
    trialState.file = null;
    trialState.busy = false;
    trialState.lastFocus = document.activeElement;
    trialState.messages = [{
      role: 'assistant',
      content: `你好，我是${item.title}，很高兴见到你。想了解什么可以直接问我，也可以发个文件给我试试看（txt / md / json / csv / pdf / docx / xlsx，2MB 以内）。`
    }];
    const modal = el('trialModal');
    const avatar = el('trialAvatar');
    const title = el('trialTitle');
    const subtitle = el('trialSubtitle');
    if (avatar) avatar.src = item.avatar || '';
    if (title) title.textContent = `${item.title} · 在线咨询`;
    if (subtitle) subtitle.textContent = `${item.categoryLabel || 'AI 员工'} · 在线体验对话与文件处理`;
    const input = el('trialInput');
    if (input) input.value = '';
    renderTrialFile();
    renderTrialMessages();
    if (modal) modal.hidden = false;
    if (input) window.setTimeout(() => input.focus({ preventScroll: true }), 30);
  }

  function closeTrial() {
    const modal = el('trialModal');
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    trialState.item = null;
    trialState.file = null;
    trialState.busy = false;
    const input = el('trialFileInput');
    if (input) input.value = '';
    if (trialState.lastFocus && typeof trialState.lastFocus.focus === 'function') {
      trialState.lastFocus.focus({ preventScroll: true });
    }
  }

  function renderTrialFile() {
    const row = el('trialFileRow');
    const name = el('trialFileName');
    if (!row || !name) return;
    if (trialState.file) {
      row.hidden = false;
      name.textContent = `${trialState.file.name}（${Math.max(1, Math.round(trialState.file.size / 1024))}KB）`;
    } else {
      row.hidden = true;
      name.textContent = '';
    }
  }

  function selectTrialFile(file) {
    if (!file) return;
    const lower = String(file.name || '').toLowerCase();
    const supported = TRIAL_EXTENSIONS.some((ext) => lower.endsWith(ext));
    if (!supported) {
      toast('仅支持 txt / md / json / csv / pdf / docx / xlsx 文件');
      return;
    }
    if (file.size > TRIAL_MAX_FILE_BYTES) {
      toast('文件过大，请上传 2MB 以内的文件');
      return;
    }
    trialState.file = file;
    renderTrialFile();
  }

  function readFileDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('文件读取失败'));
      reader.readAsDataURL(file);
    });
  }

  function sendTrialMessage() {
    if (trialState.busy || !trialState.item) return;
    const input = el('trialInput');
    const text = input ? input.value.trim() : '';
    const file = trialState.file;
    if (!text && !file) {
      toast('请输入问题或选择文件');
      return;
    }
    const item = trialState.item;
    const pkgId = item.pkgId || String(item.id || '');
    if (!pkgId) return;
    const displayText = text || `请阅读并处理文件：${file.name}`;
    trialState.messages.push({ role: 'user', content: displayText, fileName: file ? file.name : '' });
    trialState.file = null;
    if (input) input.value = '';
    const fileInput = el('trialFileInput');
    if (fileInput) fileInput.value = '';
    renderTrialFile();
    trialState.busy = true;
    const sendBtn = el('trialSend');
    if (sendBtn) sendBtn.disabled = true;
    renderTrialMessages();

    const history = trialState.messages
      .filter((message) => message.role === 'user' || message.role === 'assistant')
      .map((message) => ({ role: message.role, content: message.content }));
    const prepare = file ? readFileDataUrl(file).then((dataUrl) => ({ name: file.name, content_base64: dataUrl })) : Promise.resolve(null);
    prepare
      .then((filePayload) => fetchJson(`${API_BASE}/api/market/employees/${encodeURIComponent(pkgId)}/trial-chat`, 95000, {
        method: 'POST',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': readCookie('csrf_token') },
        body: JSON.stringify({ messages: history, file: filePayload })
      }))
      .then((payload) => {
        const reply = payload && typeof payload.content === 'string' ? payload.content.trim() : '';
        if (!reply) throw new Error('在线体验未返回内容，请稍后重试。');
        trialState.messages.push({ role: 'assistant', content: reply });
      })
      .catch((error) => {
        const message = error && error.message ? error.message : '在线体验暂时不可用，请稍后重试。';
        trialState.messages.push({ role: 'system', content: `提示：${message}` });
      })
      .finally(() => {
        trialState.busy = false;
        if (sendBtn) sendBtn.disabled = false;
        if (trialState.item) renderTrialMessages();
      });
  }

  function bindEvents() {
    document.addEventListener('scroll', () => {
      const header = document.querySelector('.en-header');
      if (header) header.classList.toggle('is-scrolled', window.scrollY > 8);
    }, { passive: true });

    const navToggle = el('navToggle');
    const mainNav = el('mainNav');
    if (navToggle && mainNav) {
      navToggle.addEventListener('click', () => {
        const open = mainNav.classList.toggle('is-open');
        navToggle.setAttribute('aria-expanded', String(open));
      });
      mainNav.querySelectorAll('a').forEach((link) => {
        link.addEventListener('click', () => {
          mainNav.classList.remove('is-open');
          navToggle.setAttribute('aria-expanded', 'false');
        });
      });
    }

    const heroForm = el('heroSearch');
    const heroInput = el('heroQuery');
    let queryTimer = null;
    if (heroForm && heroInput) {
      heroForm.addEventListener('submit', (event) => {
        event.preventDefault();
        state.query = heroInput.value.trim();
        state.visible = PAGE_SIZE;
        renderCards();
        el('employees').scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
      heroInput.addEventListener('input', () => {
        window.clearTimeout(queryTimer);
        queryTimer = window.setTimeout(() => {
          state.query = heroInput.value.trim();
          state.visible = PAGE_SIZE;
          renderCards();
        }, 140);
      });
    }

    document.querySelectorAll('.quick-searches button').forEach((button) => {
      button.addEventListener('click', () => {
        const query = button.dataset.search || '';
        state.query = query;
        if (heroInput) heroInput.value = query;
        state.visible = PAGE_SIZE;
        renderCards();
        el('employees').scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    });

    el('filters').addEventListener('click', (event) => {
      const categoryBtn = event.target.closest('[data-category]');
      if (!categoryBtn) return;
      state.category = categoryBtn.dataset.category;
      renderCategoryFilters();
      state.visible = PAGE_SIZE;
      renderCards();
    });

    el('filters').addEventListener('change', (event) => {
      const facetInput = event.target.closest('[data-facet]');
      if (facetInput) {
        const set = state[facetInput.dataset.facet];
        if (!set) return;
        if (facetInput.checked) set.add(facetInput.value);
        else set.delete(facetInput.value);
        state.visible = PAGE_SIZE;
        renderCards();
        return;
      }
      if (event.target.id === 'shortlistOnly') {
        state.shortlistOnly = event.target.checked;
        state.visible = PAGE_SIZE;
        renderCards();
      }
    });

    const shortlistNav = el('shortlistNav');
    if (shortlistNav) {
      shortlistNav.addEventListener('click', (event) => {
        event.preventDefault();
        state.shortlistOnly = true;
        state.visible = PAGE_SIZE;
        renderSidebar();
        renderCards();
        el('employees').scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    }

    function clearAllFilters() {
      state.category = 'all';
      state.query = '';
      state.price.clear();
      state.industry.clear();
      state.license.clear();
      state.shortlistOnly = false;
      if (heroInput) heroInput.value = '';
      state.visible = PAGE_SIZE;
      renderAll();
    }

    el('clearFilters').addEventListener('click', clearAllFilters);
    const emptyClear = el('emptyClear');
    if (emptyClear) emptyClear.addEventListener('click', clearAllFilters);
    const retryCatalog = el('retryCatalog');
    if (retryCatalog) retryCatalog.addEventListener('click', () => loadCatalog(0));

    el('sortSelect').addEventListener('change', (event) => {
      state.sort = event.target.value;
      state.visible = PAGE_SIZE;
      renderCards();
    });

    el('loadMore').addEventListener('click', () => {
      state.visible += PAGE_SIZE;
      renderCards();
    });

    function itemFromCard(card) {
      if (!card) return null;
      return state.items.find((item) => item.id === card.dataset.id) || null;
    }

    el('employeeGrid').addEventListener('click', (event) => {
      const card = event.target.closest('.emp-card');
      if (!card) return;
      const item = itemFromCard(card);
      if (!item) return;
      const actionBtn = event.target.closest('[data-action]');
      if (actionBtn) {
        const action = actionBtn.dataset.action;
        if (action === 'save') {
          event.stopPropagation();
          updateShortlist(item, actionBtn);
          return;
        }
        if (action === 'details') {
          event.preventDefault();
          openDrawer(item);
          return;
        }
      }
      openDrawer(item);
    });

    el('employeeGrid').addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      const card = event.target.closest('.emp-card');
      if (!card || event.target.closest('button, a')) return;
      event.preventDefault();
      const item = itemFromCard(card);
      if (item) openDrawer(item);
    });

    el('activeChips').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-clear]');
      if (!btn) return;
      const facet = btn.dataset.clear;
      const value = btn.dataset.value;
      if (facet === 'query') {
        state.query = '';
        if (heroInput) heroInput.value = '';
      } else if (facet === 'category') {
        state.category = 'all';
      } else if (facet === 'price') {
        state.price.delete(value);
      } else if (facet === 'industry') {
        state.industry.delete(value);
      } else if (facet === 'license') {
        state.license.delete(value);
      } else if (facet === 'shortlist') {
        state.shortlistOnly = false;
      }
      state.visible = PAGE_SIZE;
      renderSidebar();
      renderCards();
    });

    el('drawerContent').addEventListener('click', (event) => {
      if (event.target.closest('.drawer-close')) {
        closeDrawer();
        return;
      }
      const trialBtn = event.target.closest('[data-trial]');
      if (trialBtn) {
        const item = state.items.find((entry) => entry.id === trialBtn.dataset.trial);
        if (item) {
          closeDrawer(false);
          openTrial(item);
        }
        return;
      }
      const saveBtn = event.target.closest('[data-save]');
      if (saveBtn) {
        const item = state.items.find((entry) => entry.id === saveBtn.dataset.save);
        if (item) updateShortlist(item, saveBtn);
      }
    });

    el('overlay').addEventListener('click', () => closeDrawer());

    const trialModal = el('trialModal');
    const trialClose = el('trialClose');
    const trialForm = el('trialForm');
    const trialInput = el('trialInput');
    const trialFileInput = el('trialFileInput');
    const trialFileClear = el('trialFileClear');
    if (trialClose) trialClose.addEventListener('click', closeTrial);
    if (trialModal) {
      trialModal.addEventListener('click', (event) => {
        if (event.target === trialModal) closeTrial();
      });
    }
    if (trialForm) {
      trialForm.addEventListener('submit', (event) => {
        event.preventDefault();
        sendTrialMessage();
      });
    }
    if (trialInput) {
      trialInput.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          sendTrialMessage();
        }
      });
    }
    if (trialFileInput) {
      trialFileInput.addEventListener('change', (event) => {
        const file = event.target.files && event.target.files[0];
        if (file) selectTrialFile(file);
        event.target.value = '';
      });
    }
    if (trialFileClear) {
      trialFileClear.addEventListener('click', () => {
        trialState.file = null;
        renderTrialFile();
        if (trialFileInput) trialFileInput.value = '';
      });
    }

    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      if (trialModal && !trialModal.hidden) {
        closeTrial();
        return;
      }
      closeDrawer();
    });

    const mobileFilterBtn = el('mobileFilterBtn');
    const filters = el('filters');
    if (mobileFilterBtn && filters) {
      mobileFilterBtn.addEventListener('click', () => {
        const open = filters.classList.toggle('is-open');
        mobileFilterBtn.setAttribute('aria-expanded', String(open));
        mobileFilterBtn.textContent = open ? '收起筛选' : '筛选';
      });
    }
    const filtersDone = el('filtersDone');
    if (filtersDone && filters) {
      filtersDone.addEventListener('click', () => {
        filters.classList.remove('is-open');
        if (mobileFilterBtn) {
          mobileFilterBtn.setAttribute('aria-expanded', 'false');
          mobileFilterBtn.textContent = '筛选';
        }
        el('resultCount').scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    }

    document.querySelectorAll('[data-custom-link]').forEach((link) => {
      link.href = customMailto();
    });
  }

  renderHero();
  renderAll();
  bindEvents();
  loadCatalog(0);
  }

  if (window.XCAGICatalog) {
    boot();
  } else {
    const script = document.createElement('script');
    script.src = CORE_SRC;
    script.onload = boot;
    script.onerror = function () {
      showBootError('市场模块未能加载，请检查网络后刷新页面。');
    };
    document.head.appendChild(script);
  }
})();
