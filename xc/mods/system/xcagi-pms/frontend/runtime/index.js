// xc/mods/xcagi-pms/frontend/src/index.js
var statuses = {
  planned: "\u5DF2\u8BA1\u5212",
  active: "\u8FDB\u884C\u4E2D",
  closed: "\u5DF2\u7ED3\u9879",
  accepted: "\u5DF2\u9A8C\u6536",
  in_progress: "\u6267\u884C\u4E2D",
  done: "\u5DF2\u5B8C\u6210",
  submitted: "\u5F85\u6838\u9A8C",
  verified: "\u5DF2\u6838\u9A8C"
};
function el(tag, text) {
  const node = document.createElement(tag);
  if (text !== void 0) node.textContent = text;
  return node;
}
function button(text, action) {
  const node = el("button", text);
  node.type = "button";
  node.onclick = action;
  return node;
}
function input(container, label, name, type = "text", required = true) {
  const wrapper = el("label", label);
  const control = el("input");
  Object.assign(control, { name, type, required });
  wrapper.append(control);
  container.append(wrapper);
  return control;
}
function mount(root, sdk) {
  const css = el("link");
  css.rel = "stylesheet";
  css.href = new URL("./index.css", import.meta.url).href;
  document.head.append(css);
  const section = el("section");
  section.className = "xcagi-pms";
  const navigation = el("nav");
  navigation.setAttribute("aria-label", "\u9879\u76EE\u4E1A\u52A1");
  const message = el("p");
  message.setAttribute("role", "status");
  const controls = el("fieldset");
  controls.setAttribute("aria-label", "\u9879\u76EE\u7BA1\u7406\u5DE5\u4F5C\u53F0");
  const page = el("div");
  controls.append(navigation, page);
  section.append(el("h1", "PMS \u9879\u76EE\u7BA1\u7406"), message, controls);
  root.replaceChildren(section);
  let contract;
  let entity;
  let parentCode = "";
  let progressCode = null;
  let rows = [];
  let next = null;
  let busy = false;
  let active = true;
  const current = () => active && !sdk.signal.aborted;
  async function request(path, init = {}) {
    const response = await sdk.request("/workspace" + path, init);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(typeof error.detail === "string" ? error.detail : "\u8BF7\u6C42\u5931\u8D25\uFF0C\u8BF7\u6838\u5BF9\u8F93\u5165\u548C\u6743\u9650\u3002");
    }
    return response.json();
  }
  async function run(action) {
    if (busy || !current()) return;
    busy = true;
    controls.disabled = true;
    message.textContent = "\u6B63\u5728\u5904\u7406\u2026";
    try {
      const notice = await action();
      if (current()) message.textContent = notice || "";
    } catch (error) {
      if (current()) message.textContent = error.message || "\u64CD\u4F5C\u5931\u8D25\uFF0C\u8BF7\u91CD\u8BD5\u3002";
    } finally {
      busy = false;
      if (current()) controls.disabled = false;
    }
  }
  const reference = () => entity.fields.find((field) => field.type === "reference");
  const parentEntity = () => contract.entities.find((item) => item.id === reference()?.target);
  function openEditor(record) {
    const form = formForRecords(record);
    page.querySelector(".pms-editor").replaceWith(form);
    form.querySelector("input:not([readonly])")?.focus();
  }
  function formForRecords(record) {
    const form = el("form");
    form.className = "pms-editor";
    form.append(el("h3", record ? "\u7F16\u8F91\u8BA1\u5212 \xB7 " + record.code : "\u767B\u8BB0" + entity.label));
    const code = input(form, "\u4E1A\u52A1\u7F16\u53F7", "code");
    code.value = record?.code ?? "";
    code.readOnly = Boolean(record);
    code.maxLength = 64;
    code.pattern = "[A-Za-z0-9_\\-]+";
    const values = /* @__PURE__ */ new Map();
    for (const field of entity.fields) {
      const control = input(form, field.label, field.key, field.type === "date" ? "date" : "text");
      if (field.type === "reference") {
        control.placeholder = "\u8BF7\u8F93\u5165" + parentEntity().label + "\u7F16\u53F7";
        control.value = parentCode;
      }
      if (record) {
        control.value = record.data[field.key];
        control.readOnly = !entity.editable_plan_fields.includes(field.key);
      }
      values.set(field.key, control);
    }
    form.append(el("button", record ? "\u4FDD\u5B58\u8BA1\u5212\u4FEE\u6539" : "\u4FDD\u5B58" + entity.label));
    if (record) form.append(button("\u53D6\u6D88\u4FEE\u6539", () => openEditor()));
    form.onsubmit = (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      void run(async () => {
        const data = Object.fromEntries(Array.from(values, ([key, control]) => [key, control.value.trim()]));
        let path = "/" + entity.id;
        let payload = { code: code.value.trim(), data };
        if (record) {
          const changed = entity.editable_plan_fields.filter((key) => data[key] !== record.data[key]);
          if (!changed.length) return "\u8BA1\u5212\u5185\u5BB9\u6CA1\u6709\u6539\u52A8\u3002";
          path += "/" + encodeURIComponent(record.code) + "/plan";
          payload = { revision: record.revision, changes: Object.fromEntries(changed.map((key) => [key, data[key]])) };
        }
        const saved = await request(path, {
          method: record ? "PATCH" : "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        if (!current()) return;
        form.replaceWith(formForRecords());
        await list();
        return "\u5DF2\u4FDD\u5B58 " + saved.code;
      });
    };
    return form;
  }
  async function advance(row) {
    await request("/" + entity.id + "/" + encodeURIComponent(row.code) + "/advance", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision: row.revision })
    });
    if (current()) await list();
    return "\u5DF2\u66F4\u65B0 " + row.code;
  }
  async function showProgress(code) {
    progressCode = code;
    const panel = page.querySelector(".pms-progress");
    panel.replaceChildren(el("h3", code + " \xB7 \u9879\u76EE\u8FDB\u5EA6"), button("\u5237\u65B0\u8FDB\u5EA6", () => run(() => showProgress(code))));
    const progress = await request("/projects/" + encodeURIComponent(code) + "/progress");
    if (!current()) return;
    const table = el("table");
    const caption = table.createCaption();
    caption.textContent = "\u7EDF\u8BA1\u65E5\u671F " + progress.as_of;
    const header = table.createTHead().insertRow();
    for (const label of ["\u9879\u76EE\u5185\u5BB9", "\u603B\u6570", "\u5DF2\u5B8C\u6210", "\u903E\u671F\u672A\u5B8C\u6210"]) {
      const th = el("th", label);
      th.scope = "col";
      header.append(th);
    }
    const body = table.createTBody();
    for (const [kind, label] of [["milestones", "\u91CC\u7A0B\u7891"], ["tasks", "\u4EFB\u52A1"]]) {
      const counts = progress[kind];
      const row = body.insertRow();
      for (const value of [label, counts.total, counts.completed, counts.overdue]) row.insertCell().textContent = value;
    }
    panel.append(table);
    if (!progress.milestones.total && !progress.tasks.total) panel.append(el("p", "\u9879\u76EE\u5C1A\u672A\u767B\u8BB0\u91CC\u7A0B\u7891\u6216\u4EFB\u52A1\u3002"));
  }
  function planHistory(record) {
    const history = el("details");
    const entries = el("div");
    history.append(el("summary", "\u8BA1\u5212\u53D8\u66F4\u8BB0\u5F55"), entries);
    async function load(after = 0) {
      const path = "/" + entity.id + "/" + encodeURIComponent(record.code) + "/plan-history?after=" + after;
      const data = await request(path);
      if (!current()) return;
      entries.querySelector("button")?.remove();
      if (!after) entries.replaceChildren();
      if (!data.changes.length && !after) entries.append(el("p", "\u6682\u65E0\u8BA1\u5212\u53D8\u66F4\u3002"));
      for (const change of data.changes) {
        entries.append(el("p", "\u7248\u672C " + change.revision + " \xB7 \u7ECF\u529E\u4EBA " + change.changed_by + " \xB7 " + change.changed_at));
        for (const field of entity.fields.filter((field2) => Object.hasOwn(change.after, field2.key))) {
          entries.append(el("p", field.label + "\uFF1A" + change.before[field.key] + " \u2192 " + change.after[field.key]));
        }
      }
      if (data.next_after != null) entries.append(button("\u52A0\u8F7D\u66F4\u591A\u53D8\u66F4", () => run(() => load(data.next_after))));
    }
    history.ontoggle = () => {
      if (history.open && !busy) void run(() => load());
    };
    return history;
  }
  function renderRecords(target) {
    const child = contract.entities.find((item) => item.fields.some((field) => field.target === entity.id));
    const table = el("table");
    const header = table.createTHead().insertRow();
    const columns = ["\u7F16\u53F7", ...entity.fields.map((field) => field.label), "\u72B6\u6001"];
    if (entity.id === "acceptances") columns.push("\u6838\u9A8C\u4EBA", "\u6838\u9A8C\u65F6\u95F4\uFF08UTC\uFF09");
    for (const title of [...columns, "\u64CD\u4F5C"]) {
      const th = el("th", title);
      th.scope = "col";
      header.append(th);
    }
    const body = table.createTBody();
    for (const record of rows) {
      const row = body.insertRow();
      for (const value of [record.code, ...entity.fields.map((field) => record.data[field.key]), statuses[record.status] ?? record.status]) {
        row.insertCell().textContent = value;
      }
      if (entity.id === "acceptances") {
        row.insertCell().textContent = record.verification?.verified_by ?? "\u5F85\u6838\u9A8C";
        row.insertCell().textContent = record.verification?.verified_at ?? "\u2014";
      }
      const actions = row.insertCell();
      const nextStage = entity.statuses[record.stage + 1];
      if (contract.can_edit === true && nextStage) {
        if (entity.editable_plan_fields?.length) actions.append(button("\u7F16\u8F91\u8BA1\u5212", () => openEditor(record)));
        actions.append(button("\u8F6C\u4E3A" + (statuses[nextStage] ?? nextStage), () => run(() => advance(record))));
      }
      if (entity.editable_plan_fields?.length) actions.append(planHistory(record));
      if (entity.id === "projects") actions.append(button("\u67E5\u770B\u8FDB\u5EA6", () => run(() => showProgress(record.code))));
      if (child) actions.append(button("\u67E5\u770B" + child.label, () => run(() => select(child, record.code))));
    }
    target.replaceChildren(rows.length ? table : el("p", "\u6682\u65E0\u7B26\u5408\u6761\u4EF6\u7684\u8BB0\u5F55\u3002"));
    if (next) target.append(button("\u52A0\u8F7D\u66F4\u591A", () => run(() => list(true))));
  }
  async function list(more = false) {
    const params = new URLSearchParams();
    if (parentCode && reference()) {
      params.set("ref_field", reference().key);
      params.set("ref_code", parentCode);
    }
    if (more && next) params.set("after", next);
    const data = await request("/" + entity.id + (params.size ? "?" + params : ""));
    if (!current()) return;
    rows = more ? [...rows, ...data.records] : data.records;
    next = data.next_after;
    renderRecords(page.querySelector(".pms-records"));
    if (!more && progressCode) await showProgress(progressCode);
  }
  async function select(target, filter = "") {
    entity = target;
    parentCode = filter;
    progressCode = null;
    rows = [];
    next = null;
    navigation.replaceChildren();
    for (const item of contract.entities) {
      const tab = button(item.label, () => run(() => select(item)));
      tab.setAttribute("aria-pressed", String(entity.id === item.id));
      navigation.append(tab);
    }
    page.replaceChildren(el("h2", entity.label));
    if (contract.can_edit === true) page.append(formForRecords());
    const filterForm = el("form");
    if (reference()) {
      const filterInput = input(filterForm, "\u6309" + parentEntity().label + "\u7F16\u53F7\u7B5B\u9009", "filter", "text", false);
      filterInput.value = parentCode;
      filterForm.append(el("button", "\u7B5B\u9009"));
      filterForm.onsubmit = (event) => {
        event.preventDefault();
        void run(() => select(entity, filterInput.value.trim()));
      };
    }
    filterForm.append(button("\u5237\u65B0\u5217\u8868", () => run(() => list())));
    const output = el("div");
    output.className = "pms-records";
    const progressPanel = el("section");
    progressPanel.className = "pms-progress";
    progressPanel.setAttribute("aria-label", "\u6240\u9009\u9879\u76EE\u8FDB\u5EA6");
    page.append(filterForm, progressPanel, output);
    await list();
  }
  async function loadWorkspace() {
    contract = await request("");
    if (current()) await select(contract.entities[0]);
  }
  page.append(button("\u91CD\u65B0\u8BFB\u53D6\u5DE5\u4F5C\u53F0", () => run(loadWorkspace)));
  void run(loadWorkspace);
  return () => {
    active = false;
    css.remove();
    root.replaceChildren();
  };
}
export {
  mount
};
