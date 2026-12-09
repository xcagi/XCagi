// xc/mods/xcagi-oa/frontend/src/fields.js
var kinds = {
  oa_leave: { label: "\u8BF7\u5047", fields: [
    ["leave_type", "\u5047\u522B", "text"],
    ["start_date", "\u5F00\u59CB\u65E5\u671F", "date"],
    ["end_date", "\u7ED3\u675F\u65E5\u671F", "date"]
  ] },
  oa_travel: { label: "\u51FA\u5DEE", fields: [
    ["destination", "\u76EE\u7684\u5730", "text"],
    ["start_date", "\u51FA\u53D1\u65E5\u671F", "date"],
    ["end_date", "\u8FD4\u7A0B\u65E5\u671F", "date"]
  ] },
  oa_expense: { label: "\u8D39\u7528\u62A5\u9500", fields: [
    ["category", "\u8D39\u7528\u7C7B\u522B", "text"],
    ["expense_date", "\u8D39\u7528\u53D1\u751F\u65E5\u671F", "date"],
    ["amount", "\u62A5\u9500\u91D1\u989D\uFF08\u5143\uFF09", "amount"]
  ] },
  oa_seal: { label: "\u7528\u5370", fields: [
    ["document_name", "\u6587\u4EF6\u540D\u79F0", "text"],
    ["seal_type", "\u5370\u7AE0\u79CD\u7C7B", "text"],
    ["copies", "\u7528\u5370\u4EFD\u6570", "integer"]
  ] }
};
function el(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== void 0) item.textContent = text;
  if (className) item.className = className;
  return item;
}
function button(label, onClick, className) {
  const item = el("button", label, className);
  item.type = "button";
  item.onclick = onClick;
  return item;
}
function field(parent, label, input) {
  const wrapper = el("label", void 0, "oa-field");
  wrapper.append(el("span", label), input);
  parent.append(wrapper);
  return input;
}
function option(value, label) {
  const item = el("option", label);
  item.value = value;
  return item;
}
function newKey() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

// xc/mods/xcagi-oa/frontend/src/compose.js
function configurePanel(kind, request, reload, selectedFlow) {
  const panel = el("details", void 0, "oa-config");
  panel.append(el("summary", "\u914D\u7F6E\u5BA1\u6279\u6D41\u7A0B"));
  const form = el("form");
  const name = field(form, "\u6D41\u7A0B\u540D\u79F0", el("input"));
  Object.assign(name, { required: true, maxLength: 128, value: kinds[kind].label + "\u5BA1\u6279" });
  const reviewer = field(form, "\u5BA1\u6279\u4EBA", el("select"));
  reviewer.required = true;
  const message = el("p");
  message.setAttribute("role", "status");
  const save = el("button", "\u4FDD\u5B58\u6D41\u7A0B");
  save.disabled = true;
  let loaded = false;
  let loading = false;
  async function loadReviewers() {
    if (loaded || loading || !panel.open) return;
    loading = true;
    message.textContent = "\u6B63\u5728\u8BFB\u53D6\u5BA1\u6279\u4EBA\u2026";
    try {
      const { data } = await request("/reviewers");
      reviewer.replaceChildren(option("", "\u8BF7\u9009\u62E9\u5BA1\u6279\u4EBA"), ...data.map((row) => option(row.id, row.name)));
      loaded = true;
      save.disabled = !data.length;
      message.textContent = data.length ? "" : "\u5F53\u524D\u4F01\u4E1A\u6CA1\u6709\u53EF\u6307\u6D3E\u7684\u5BA1\u6279\u4EBA\u3002";
    } catch (error) {
      message.replaceChildren(error.message + " ", button("\u91CD\u8BD5", loadReviewers));
    } finally {
      loading = false;
    }
  }
  panel.ontoggle = loadReviewers;
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled || !form.reportValidity()) return;
    save.disabled = true;
    try {
      await request("/flows", { business_type: kind, flow_name: name.value.trim(), reviewer_id: Number(reviewer.value) });
      await reload();
    } catch (error) {
      message.textContent = error.message;
      save.disabled = false;
    }
  };
  form.append(save, message);
  panel.append(form);
  if (selectedFlow()) {
    const decision = el("div", void 0, "oa-config");
    const retire = button("\u505C\u7528\u6240\u9009\u6D41\u7A0B", () => {
      const selected = selectedFlow();
      if (!selected) return;
      const notice = el("p", "\u505C\u7528\u201C" + selected.flow_name + "\u201D\u4EC5\u5F71\u54CD\u65B0\u7533\u8BF7\uFF0C\u5DF2\u6709\u7533\u8BF7\u4ECD\u6309\u539F\u6D41\u7A0B\u529E\u7406\u3002");
      const confirm = button("\u786E\u8BA4\u505C\u7528", async () => {
        confirm.disabled = cancel.disabled = true;
        try {
          await request("/flows/" + selected.id + "/active", { is_active: false }, "PATCH");
          await reload();
        } catch (error) {
          notice.textContent = error.message;
          confirm.disabled = cancel.disabled = false;
        }
      });
      const cancel = button("\u53D6\u6D88", () => decision.replaceChildren(retire));
      decision.replaceChildren(notice, confirm, cancel);
    });
    decision.append(retire);
    panel.append(decision);
  }
  return panel;
}
function composer(request, onReceipt) {
  const panel = el("section", void 0, "oa-panel");
  const form = el("form");
  const controls = el("fieldset");
  const category = field(controls, "\u7533\u8BF7\u7C7B\u578B", el("select"));
  category.name = "business_type";
  for (const [id, kind] of Object.entries(kinds)) category.append(option(id, kind.label));
  const flow = field(controls, "\u5BA1\u6279\u6D41\u7A0B", el("select"));
  Object.assign(flow, { name: "flow_key", required: true });
  const config = el("div");
  const flowMessage = el("p");
  flowMessage.setAttribute("role", "status");
  controls.append(flowMessage);
  const title = field(controls, "\u7533\u8BF7\u6807\u9898", el("input"));
  Object.assign(title, { name: "title", maxLength: 128, required: true });
  const inputs = el("div", void 0, "oa-fields");
  controls.append(inputs);
  const reason = field(controls, "\u4E8B\u7531", el("textarea"));
  Object.assign(reason, { name: "description", rows: 3, required: true, maxLength: 2e3 });
  const submit = el("button", "\u63D0\u4EA4\u7533\u8BF7", "oa-primary");
  const feedback = el("p");
  feedback.setAttribute("role", "status");
  controls.append(submit, feedback);
  form.append(controls);
  panel.append(form, config);
  let fields = [];
  let revision = 0;
  let attempt = null;
  async function loadFlows() {
    const selected = category.value;
    const version = ++revision;
    flow.disabled = submit.disabled = true;
    flow.replaceChildren(option("", "\u6B63\u5728\u8BFB\u53D6\u6D41\u7A0B\u2026"));
    config.replaceChildren();
    flowMessage.replaceChildren();
    try {
      const result = await request("/flows?business_type=" + selected);
      if (version !== revision) return;
      const rows = result.data;
      flow.replaceChildren(...rows.length ? rows.map((row) => option(row.flow_key, row.flow_name)) : [option("", "\u5C1A\u672A\u914D\u7F6E")]);
      flow.disabled = submit.disabled = !rows.length;
      if (!rows.length) flowMessage.textContent = "\u8BF7\u7531\u4F01\u4E1A\u7BA1\u7406\u5458\u4E3A\u6B64\u7C7B\u7533\u8BF7\u914D\u7F6E\u5BA1\u6279\u6D41\u7A0B\u3002";
      if (result.can_configure) config.append(configurePanel(selected, request, loadFlows, () => rows.find((row) => row.flow_key === flow.value)));
    } catch (error) {
      if (version !== revision) return;
      flow.replaceChildren(option("", "\u6D41\u7A0B\u8BFB\u53D6\u5931\u8D25"));
      flowMessage.replaceChildren(error.message + " ", button("\u91CD\u65B0\u8BFB\u53D6\u6D41\u7A0B", loadFlows));
    }
  }
  function renderKind() {
    inputs.replaceChildren();
    feedback.replaceChildren();
    fields = kinds[category.value].fields.map(([key, label, type]) => {
      const input = field(inputs, label, el("input"));
      Object.assign(input, { name: key, required: true, type: type === "amount" || type === "integer" ? "number" : type });
      if (type === "amount") Object.assign(input, { min: "0.01", max: "999999999999.99", step: "0.01" });
      if (type === "integer") Object.assign(input, { min: "1", max: "1000000", step: "1" });
      if (type === "text") input.maxLength = 128;
      return input;
    });
    const start = form.elements.namedItem("start_date"), end = form.elements.namedItem("end_date");
    if (start && end) start.oninput = () => {
      end.min = start.value;
    };
    return loadFlows();
  }
  category.onchange = renderKind;
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (controls.disabled || submit.disabled || !form.reportValidity()) return;
    for (const input of [title, reason, ...fields]) {
      if (!input.value.trim()) {
        input.setCustomValidity("\u8BF7\u586B\u5199\u6B64\u9879\u3002");
        input.reportValidity();
        input.oninput = () => input.setCustomValidity("");
        return;
      }
    }
    const businessData = Object.fromEntries(fields.map((input) => [input.name, input.name === "copies" ? Number(input.value) : input.value.trim()]));
    const payload = { business_type: category.value, flow_key: flow.value, title: title.value.trim(), description: reason.value.trim(), business_data: businessData };
    const signature = JSON.stringify(payload);
    if (attempt?.signature !== signature) attempt = { signature, key: newKey() };
    controls.disabled = true;
    feedback.textContent = "\u6B63\u5728\u63D0\u4EA4\u2026";
    try {
      const { data } = await request("/requests", { ...payload, idempotency_key: attempt.key });
      attempt = null;
      title.value = reason.value = "";
      for (const input of fields) {
        input.value = "";
        if (input.name === "end_date") input.min = "";
      }
      feedback.textContent = "";
      onReceipt(data);
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      controls.disabled = false;
    }
  };
  void renderKind();
  return panel;
}

// xc/mods/xcagi-oa/frontend/src/requests.js
var statuses = { pending: "\u5F85\u5BA1\u6279", in_progress: "\u5BA1\u6279\u4E2D", approved: "\u5DF2\u901A\u8FC7", rejected: "\u5DF2\u9A73\u56DE", withdrawn: "\u5DF2\u64A4\u56DE", cancelled: "\u5DF2\u53D6\u6D88" };
var actions = { submit: "\u63D0\u4EA4", approve: "\u901A\u8FC7", reject: "\u9A73\u56DE", withdraw: "\u64A4\u56DE", cancel: "\u53D6\u6D88" };
var pageSize = 20;
function dateTime(value) {
  if (!value) return "";
  const parsed = new Date(value);
  return isNaN(parsed.getTime()) ? value : parsed.toLocaleString("zh-CN", { hour12: false });
}
function recordDetail(row) {
  const detail = el("section", void 0, "oa-detail");
  detail.append(el("h3", row.title));
  const facts = el("dl");
  function fact(label, value) {
    if (value != null && value !== "") facts.append(el("dt", label), el("dd", value));
  }
  fact("\u7533\u8BF7\u7F16\u53F7", row.request_no);
  fact("\u72B6\u6001", statuses[row.status] || row.status);
  fact("\u5BA1\u6279\u6D41\u7A0B", row.flow_name);
  fact("\u7533\u8BF7\u4EBA", row.applicant_name || row.applicant_id && "\u7528\u6237 " + row.applicant_id);
  fact("\u63D0\u4EA4\u65F6\u95F4", dateTime(row.submitted_at));
  for (const [key, label] of kinds[row.business_type]?.fields || []) fact(label, row.business_data?.[key]);
  fact("\u4E8B\u7531", row.description);
  detail.append(facts, el("h4", "\u5BA1\u6279\u8BB0\u5F55"));
  const history = el("ol");
  for (const record of row.records || []) {
    history.append(el("li", [dateTime(record.action_time), record.approver_name, actions[record.action] || record.action, record.reject_reason || record.opinion].filter(Boolean).join(" \xB7 ")));
  }
  detail.append(history.childElementCount ? history : el("p", "\u6682\u65E0\u5BA1\u6279\u64CD\u4F5C\u8BB0\u5F55\u3002"));
  return detail;
}
function requestsPanel(request, queue) {
  const root = el("section", void 0, "oa-panel");
  const header = el("div", void 0, "oa-header");
  const list = el("div");
  const detail = el("div");
  const status = el("p");
  status.setAttribute("role", "status");
  const heading = { pending: "\u5F85\u6211\u5BA1\u6279", initiated: "\u6211\u7684\u7533\u8BF7", reviewed: "\u6211\u5DF2\u5BA1\u6279" }[queue];
  let page = 1, loadSeq = 0, detailSeq = 0;
  header.append(el("h2", heading), button("\u5237\u65B0\u5217\u8868", () => refresh()));
  root.append(header, status, list, detail);
  async function openDetail(id) {
    const seq = ++detailSeq;
    detail.replaceChildren(el("p", "\u6B63\u5728\u8BFB\u53D6\u7533\u8BF7\u8BE6\u60C5\u2026"));
    try {
      const { data: row } = await request("/requests/" + id);
      if (seq !== detailSeq) return;
      const view = recordDetail(row);
      detail.replaceChildren(view);
      if (row.can_approve || row.can_withdraw) {
        const form = el("form");
        const controls = el("fieldset");
        const opinion = el("textarea");
        if (row.can_approve) {
          Object.assign(opinion, { rows: 2, maxLength: 2e3, name: "opinion" });
          field(controls, "\u5BA1\u6279\u610F\u89C1\uFF08\u9A73\u56DE\u65F6\u5FC5\u586B\uFF09", opinion);
          opinion.oninput = () => opinion.setCustomValidity("");
        }
        const buttons = el("div", void 0, "oa-actions");
        const feedback = el("p");
        feedback.setAttribute("role", "status");
        let saving = false;
        async function decide(action) {
          if (saving) return;
          const comment = opinion.value.trim();
          if (action === "reject" && !comment) {
            opinion.setCustomValidity("\u8BF7\u586B\u5199\u9A73\u56DE\u539F\u56E0\u3002");
            opinion.reportValidity();
            return;
          }
          controls.disabled = saving = true;
          feedback.textContent = "\u6B63\u5728\u529E\u7406\u2026";
          try {
            const body = action === "approve" ? { opinion: comment } : action === "reject" ? { reason: comment } : {};
            await request("/requests/" + row.id + "/" + action, body);
            if (seq === detailSeq) {
              status.textContent = "\u5DF2" + actions[action] + "\u7533\u8BF7\u3002";
              await refresh(true);
            }
          } catch (error) {
            if (seq === detailSeq) feedback.textContent = error.message;
          } finally {
            controls.disabled = saving = false;
          }
        }
        if (row.can_approve) buttons.append(button("\u540C\u610F\u7533\u8BF7", () => decide("approve"), "oa-primary"), button("\u9A73\u56DE\u7533\u8BF7", () => decide("reject")));
        if (row.can_withdraw) buttons.append(button("\u64A4\u56DE\u7533\u8BF7", () => decide("withdraw")));
        controls.append(buttons, feedback);
        form.onsubmit = (event) => event.preventDefault();
        form.append(controls);
        view.append(form);
      }
    } catch (error) {
      if (seq === detailSeq) detail.replaceChildren(error.message + " ", button("\u91CD\u65B0\u8BFB\u53D6\u8BE6\u60C5", () => openDetail(id)));
    }
  }
  async function refresh(keepStatus = false) {
    const seq = ++loadSeq;
    ++detailSeq;
    detail.replaceChildren();
    list.replaceChildren(el("p", "\u6B63\u5728\u8BFB\u53D6\u7533\u8BF7\u2026"));
    if (!keepStatus) status.textContent = "";
    try {
      const result = await request("/requests?queue=" + queue + "&page=" + page + "&page_size=" + pageSize);
      if (seq !== loadSeq) return;
      const total = result.pagination.total;
      const pages = Math.max(1, Math.ceil(total / pageSize));
      if (page > pages) {
        page = pages;
        return refresh(keepStatus);
      }
      list.replaceChildren();
      const rows = el("ul", void 0, "oa-list");
      for (const item of result.data) {
        const line = el("li");
        const title = button(item.title, () => openDetail(item.id), "oa-record");
        const meta = [kinds[item.business_type]?.label, item.applicant_name, dateTime(item.submitted_at)].filter(Boolean).join(" \xB7 ");
        title.append(el("small", meta));
        line.append(title, el("span", statuses[item.status] || item.status, "oa-status"));
        rows.append(line);
      }
      list.append(rows.childElementCount ? rows : el("p", { pending: "\u5F53\u524D\u6CA1\u6709\u5F85\u4F60\u5BA1\u6279\u7684\u7533\u8BF7\u3002", initiated: "\u5C1A\u672A\u53D1\u8D77 OA \u7533\u8BF7\u3002", reviewed: "\u6682\u65E0\u5DF2\u529E\u7406\u7684\u7533\u8BF7\u3002" }[queue]));
      if (pages > 1) {
        const controls = el("div", void 0, "oa-actions");
        const prev = button("\u4E0A\u4E00\u9875", () => {
          page--;
          void refresh();
        });
        const next = button("\u4E0B\u4E00\u9875", () => {
          page++;
          void refresh();
        });
        prev.disabled = page <= 1;
        next.disabled = page >= pages;
        controls.append(prev, el("span", page + " / " + pages), next);
        list.append(controls);
      }
    } catch (error) {
      if (seq === loadSeq) list.replaceChildren(error.message + " ", button("\u91CD\u8BD5", () => refresh()));
    }
  }
  return { root, refresh, openDetail };
}

// xc/mods/xcagi-oa/frontend/src/index.js
function mount(element, sdk) {
  const style = el("link");
  style.rel = "stylesheet";
  style.href = new URL("./index.css", import.meta.url).href;
  document.head.append(style);
  const root = el("div", void 0, "oa-workspace");
  const nav = el("nav");
  nav.setAttribute("aria-label", "\u529E\u516C\u4E1A\u52A1");
  const receipt = el("p", void 0, "oa-receipt");
  receipt.setAttribute("role", "status");
  const body = el("div");
  root.append(el("h1", "OA \u529E\u516C\u81EA\u52A8\u5316"), nav, receipt, body);
  element.replaceChildren(root);
  let active = true;
  async function request(path, payload, method = "POST") {
    let response;
    try {
      response = await sdk.request(path, payload === void 0 ? void 0 : {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
    } catch {
      throw Error(payload ? "\u6682\u672A\u6536\u5230\u529E\u7406\u56DE\u6267\u3002\u8BF7\u5237\u65B0\u5217\u8868\u6838\u5BF9\uFF0C\u539F\u7533\u8BF7\u53EF\u4EE5\u91CD\u8BD5\u3002" : "\u7F51\u7EDC\u6682\u4E0D\u53EF\u7528\uFF0C\u8BF7\u91CD\u8BD5\u3002");
    }
    const result = await response.json().catch(() => null);
    if (!active || sdk.signal.aborted) throw Error("\u767B\u5F55\u4F1A\u8BDD\u5DF2\u53D8\u66F4\uFF0C\u8BF7\u91CD\u65B0\u8FDB\u5165\u5DE5\u4F5C\u53F0\u3002");
    if (!response.ok || result?.success !== true) {
      if (result?.reconciliation_required && typeof result.request_no === "string") {
        throw Error("\u63D0\u4EA4\u7ED3\u679C\u5F85\u6838\u5BF9\u3002\u8BF7\u5728\u201C\u6211\u7684\u7533\u8BF7\u201D\u4E2D\u6838\u5BF9\u7533\u8BF7\u7F16\u53F7 " + result.request_no + "\u3002");
      }
      if (response.status === 422 && Array.isArray(result?.detail)) throw Error("\u8868\u5355\u5185\u5BB9\u672A\u901A\u8FC7\u6821\u9A8C\uFF0C\u8BF7\u6838\u5BF9\u6240\u586B\u65E5\u671F\u3001\u6570\u503C\u548C\u6587\u672C\u3002");
      const message = result?.message || result?.detail;
      throw Error(response.status < 500 && typeof message === "string" ? message : payload ? "\u6682\u672A\u6536\u5230\u6709\u6548\u56DE\u6267\uFF0C\u8BF7\u5237\u65B0\u5217\u8868\u6838\u5BF9\u3002" : "\u8BFB\u53D6\u5931\u8D25\uFF0C\u8BF7\u7A0D\u540E\u91CD\u8BD5\u3002");
    }
    return result;
  }
  const initiated = requestsPanel(request, "initiated");
  const pending = requestsPanel(request, "pending");
  const form = composer(request, (data) => {
    if (!active) return;
    receipt.replaceChildren("\u5DF2\u63D0\u4EA4\u7533\u8BF7 " + data.request_no + "\u3000", button("\u67E5\u770B\u5DF2\u63D0\u4EA4\u7533\u8BF7", async () => {
      await show("initiated");
      if (active && current === "initiated") await initiated.openDetail(data.id);
    }));
  });
  const pages = {
    compose: { title: "\u53D1\u8D77\u7533\u8BF7", root: form },
    initiated: { title: "\u6211\u7684\u7533\u8BF7", ...initiated },
    pending: { title: "\u5F85\u6211\u5BA1\u6279", ...pending },
    reviewed: { title: "\u6211\u5DF2\u5BA1\u6279", ...requestsPanel(request, "reviewed") }
  };
  let current;
  function show(key) {
    current = key;
    for (const [id, page] of Object.entries(pages)) {
      if (id === key) page.button.setAttribute("aria-current", "page");
      else page.button.removeAttribute("aria-current");
    }
    body.replaceChildren(pages[key].root);
    return pages[key].refresh?.();
  }
  for (const [key, page] of Object.entries(pages)) {
    page.button = button(page.title, () => show(key));
    nav.append(page.button);
  }
  show("compose");
  return () => {
    active = false;
    style.remove();
    element.replaceChildren();
  };
}
export {
  mount
};
