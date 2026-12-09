// xc/mods/xcagi-qms/frontend/src/index.js
var stages = { incoming: "\u6765\u6599\u68C0\u9A8C", process: "\u8FC7\u7A0B\u68C0\u9A8C", final: "\u6210\u54C1\u68C0\u9A8C" };
var states = {
  pending: "\u5F85\u68C0\u9A8C",
  accepted: "\u62BD\u68C0\u5408\u683C",
  nonconforming: "\u4E0D\u5408\u683C\u5F85\u904F\u5236",
  contained: "\u5F85\u6574\u6539",
  awaiting_verification: "\u5F85\u9A8C\u8BC1",
  closed: "\u6574\u6539\u5DF2\u5173\u95ED"
};
var nextActions = {
  pending: ["inspect", "\u767B\u8BB0\u62BD\u68C0\u7ED3\u679C"],
  nonconforming: ["contain", "\u767B\u8BB0\u904F\u5236\u63AA\u65BD"],
  contained: ["correct", "\u63D0\u4EA4\u6574\u6539\u63AA\u65BD"],
  awaiting_verification: ["verify", "\u9A8C\u8BC1\u6574\u6539\u6548\u679C"]
};
var dispositions = {
  release_after_rework: "\u8FD4\u5DE5\u540E\u653E\u884C",
  return_to_supplier: "\u9000\u56DE\u4F9B\u5E94\u5546",
  scrap: "\u62A5\u5E9F",
  concession: "\u8BA9\u6B65\u63A5\u6536"
};
var eventNames = { create: "\u5EFA\u7ACB\u68C0\u9A8C\u5355", inspect: "\u62BD\u6837\u68C0\u9A8C", contain: "\u904F\u5236\u5904\u7F6E", correct: "\u539F\u56E0\u5206\u6790\u4E0E\u6574\u6539", verify: "\u6548\u679C\u9A8C\u8BC1" };
var fields = {
  stage: "\u68C0\u9A8C\u9636\u6BB5",
  batch_no: "\u6279\u6B21\u53F7",
  product: "\u4EA7\u54C1\u6216\u7269\u6599",
  standard: "\u68C0\u9A8C\u6807\u51C6\u53CA\u7248\u672C",
  lot_size: "\u6279\u91CF",
  sample_size: "\u62BD\u6837\u6570",
  accept_limit: "\u5141\u8BB8\u4E0D\u5408\u683C\u4EF6\u6570",
  defective_qty: "\u5B9E\u68C0\u4E0D\u5408\u683C\u4EF6\u6570",
  ncr_no: "\u4E0D\u5408\u683C\u5355\u53F7",
  disposition: "\u6279\u6B21\u5904\u7F6E\u51B3\u5B9A",
  note: "\u8BB0\u5F55",
  root_cause: "\u6839\u672C\u539F\u56E0",
  corrective_action: "\u6574\u6539\u63AA\u65BD",
  effective: "\u9A8C\u8BC1\u7ED3\u8BBA"
};
function node(tag, text) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = String(text);
  return element;
}
function options(entries) {
  const select = node("select");
  for (const [value, label] of Object.entries(entries)) select.append(new Option(label, value));
  return select;
}
function field(form, key, control, label = fields[key]) {
  const wrapper = node("label", label);
  Object.assign(control, { name: key, required: true });
  wrapper.append(control);
  form.append(wrapper);
  return control;
}
function integer(min, max = 1e9) {
  const input = node("input");
  Object.assign(input, { type: "number", min, step: 1 });
  if (max != null) input.max = max;
  return input;
}
function textField(tag, maxLength) {
  return Object.assign(node(tag), { maxLength });
}
function requestId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = bytes[6] & 15 | 64;
  bytes[8] = bytes[8] & 63 | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}
function display(key, value) {
  if (key === "stage") return stages[value] || value;
  if (key === "disposition") return dispositions[value] || value;
  if (key === "effective") return value ? "\u6709\u6548" : "\u65E0\u6548\uFF0C\u9000\u56DE\u6574\u6539";
  return value;
}
function mount(root, sdk) {
  let active = true;
  let listSequence = 0;
  let viewSequence = 0;
  let canEdit = false;
  let page = 1;
  let query = "";
  const perPage = 30;
  const style = node("link");
  Object.assign(style, { rel: "stylesheet", href: new URL("./index.css", import.meta.url).href });
  document.head.append(style);
  const workspace = node("section");
  workspace.className = "qms-workspace";
  const header = node("header");
  const notices = node("p");
  notices.setAttribute("role", "status");
  const editor = node("section");
  editor.className = "qms-detail";
  const list = node("section");
  const filters = node("form");
  filters.className = "qms-tools";
  const search = textField("input", 200);
  Object.assign(search, { type: "search", placeholder: "\u6279\u6B21\u3001\u4EA7\u54C1\u6216\u4E0D\u5408\u683C\u5355\u53F7" });
  search.setAttribute("aria-label", search.placeholder);
  const statusFilter = options({ "": "\u5168\u90E8\u72B6\u6001", ...states });
  statusFilter.setAttribute("aria-label", "\u68C0\u9A8C\u5355\u72B6\u6001");
  filters.append(search, statusFilter, node("button", "\u67E5\u8BE2"));
  const add = button("\u65B0\u5EFA\u68C0\u9A8C\u5355", newInspection);
  add.className = "qms-primary";
  add.hidden = true;
  header.append(node("h1", "QMS \u8D28\u91CF\u7BA1\u7406"), add);
  workspace.append(header, filters, notices, editor, list);
  root.replaceChildren(workspace);
  function run(fn) {
    notices.textContent = "";
    Promise.resolve().then(fn).catch((error) => {
      if (active && !sdk.signal.aborted) notices.textContent = error.message;
    });
  }
  function button(title, onClick) {
    const item = node("button", title);
    item.type = "button";
    item.onclick = () => run(onClick);
    return item;
  }
  async function request(path, values) {
    const response = await sdk.request(path, values && {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(values)
    });
    if (response.status >= 500) throw Error("\u670D\u52A1\u6682\u65F6\u65E0\u6CD5\u786E\u8BA4\u7ED3\u679C\uFF0C\u8BF7\u91CD\u65B0\u67E5\u8BE2\u68C0\u9A8C\u5355\u3002");
    const data = await response.json();
    if (!response.ok) {
      if (response.status === 409) throw Error("\u8BB0\u5F55\u5DF2\u53D8\u66F4\u6216\u8BF7\u6C42\u53D1\u751F\u51B2\u7A81\u3002\u8BF7\u4ECE\u5217\u8868\u91CD\u65B0\u6253\u5F00\u68C0\u9A8C\u5355\uFF0C\u6838\u5BF9\u6700\u65B0\u8BB0\u5F55\u3002");
      const issue = Array.isArray(data.detail) && data.detail[0];
      if (issue) throw Error("\u8BF7\u68C0\u67E5" + (fields[issue.loc?.at(-1)] || "\u8868\u5355\u5185\u5BB9") + "\u3002");
      throw Error(typeof data.detail === "string" ? data.detail : "\u64CD\u4F5C\u5931\u8D25\uFF0C\u8BF7\u6838\u5BF9\u8F93\u5165\u4E0E\u8D26\u53F7\u6743\u9650\u3002");
    }
    return data;
  }
  async function refresh() {
    const seq = ++listSequence;
    const params = new URLSearchParams({ page, per_page: perPage });
    if (query) params.set("q", query);
    if (statusFilter.value) params.set("status", statusFilter.value);
    const result = await request("/inspections?" + params.toString().replaceAll("..", "%2E%2E"));
    if (!active || seq !== listSequence) return;
    canEdit = result.can_edit;
    add.hidden = !canEdit;
    const maxPage = Math.max(1, Math.ceil(result.total / perPage));
    if (page > maxPage) {
      page = maxPage;
      return refresh();
    }
    const heading = node("h2", "\u68C0\u9A8C\u53F0\u8D26\uFF08" + result.total + "\uFF09");
    list.replaceChildren(heading);
    if (!result.data.length) {
      list.append(node("p", "\u5F53\u524D\u6761\u4EF6\u4E0B\u6CA1\u6709\u68C0\u9A8C\u5355\u3002"));
      return;
    }
    const scroll = node("div");
    scroll.className = "qms-scroll";
    const table = node("table");
    const columns = table.createTHead().insertRow();
    for (const title of ["\u6279\u6B21\u53F7", "\u4EA7\u54C1\u6216\u7269\u6599", "\u68C0\u9A8C\u9636\u6BB5", "\u8FDB\u5EA6", "\u62BD\u6837\u6570", "\u4E0D\u5408\u683C\u4EF6\u6570", "\u4E0D\u5408\u683C\u5355\u53F7"]) columns.append(node("th", title));
    const body = table.createTBody();
    for (const row of result.data) {
      const tr = body.insertRow();
      tr.insertCell().append(button(row.batch_no, () => open(row.id)));
      for (const value of [row.product, stages[row.stage], states[row.status], row.sample_size, row.defective_qty, row.ncr_no]) {
        tr.insertCell().textContent = String(value ?? "\u2014");
      }
    }
    scroll.append(table);
    list.append(scroll);
    if (maxPage > 1) {
      const nav = node("nav");
      const prev = button("\u4E0A\u4E00\u9875", () => {
        page--;
        return refresh();
      });
      const next = button("\u4E0B\u4E00\u9875", () => {
        page++;
        return refresh();
      });
      prev.disabled = page <= 1;
      next.disabled = page >= maxPage;
      nav.append(prev, node("span", page + " / " + maxPage), next);
      list.append(nav);
    }
  }
  function show(title, ...items) {
    const bar = node("header");
    bar.append(node("h2", title), button("\u6536\u8D77", () => {
      viewSequence++;
      editor.replaceChildren();
    }));
    editor.replaceChildren(bar, ...items);
  }
  async function open(id) {
    const seq = ++viewSequence;
    const row = await request("/inspections/" + id);
    if (active && seq === viewSequence) render(row);
  }
  function bindForm(form, path, payload, title) {
    const seq = viewSequence;
    const id = requestId();
    const save = node("button", title);
    save.className = "qms-primary";
    form.append(save);
    form.onsubmit = (event) => {
      event.preventDefault();
      if (save.disabled || !canEdit || seq !== viewSequence || !form.reportValidity()) return;
      save.disabled = true;
      run(async () => {
        try {
          const row = await request(path, { request_id: id, ...payload() });
          if (!active) return;
          if (seq === viewSequence) {
            render(row);
            notices.textContent = "\u5DF2\u4FDD\u5B58\u3002\u5F53\u524D\u72B6\u6001\uFF1A" + states[row.status];
          }
          await refresh();
        } finally {
          save.disabled = false;
        }
      });
    };
  }
  function newInspection() {
    if (!canEdit) return;
    viewSequence++;
    const form = node("form");
    const stage = field(form, "stage", options(stages));
    const batch = field(form, "batch_no", textField("input", 200));
    const product = field(form, "product", textField("input", 200));
    const standard = field(form, "standard", textField("textarea", 2e3));
    const lot = field(form, "lot_size", integer(1));
    const sample = field(form, "sample_size", integer(1));
    const limit = field(form, "accept_limit", integer(0));
    limit.value = "0";
    lot.oninput = () => {
      sample.max = lot.value;
    };
    sample.oninput = () => {
      limit.max = sample.value;
    };
    bindForm(form, "/inspections", () => ({
      stage: stage.value,
      batch_no: batch.value.trim(),
      product: product.value.trim(),
      standard: standard.value.trim(),
      lot_size: Number(lot.value),
      sample_size: Number(sample.value),
      accept_limit: Number(limit.value)
    }), "\u4FDD\u5B58\u68C0\u9A8C\u5355");
    show("\u65B0\u5EFA\u68C0\u9A8C\u5355", form);
  }
  function actionForm(row) {
    const [action, title] = nextActions[row.status];
    const form = node("form");
    form.append(node("h3", title));
    if (action === "inspect") field(form, "defective_qty", integer(0, row.sample_size));
    if (action === "correct") {
      field(form, "root_cause", textField("textarea", 2e3));
      field(form, "corrective_action", textField("textarea", 2e3));
    } else {
      if (action === "verify") {
        let updateDisposition = function() {
          disposition.disabled = effective.value !== "yes";
          disposition.parentElement.hidden = disposition.disabled;
          if (disposition.disabled) disposition.value = "";
        };
        const effective = field(form, "effective", options({ "": "\u8BF7\u9009\u62E9", yes: "\u6709\u6548\uFF0C\u5173\u95ED\u4E0D\u5408\u683C\u5355", no: "\u65E0\u6548\uFF0C\u9000\u56DE\u6574\u6539" }));
        const disposition = field(form, "disposition", options({ "": "\u8BF7\u9009\u62E9", ...dispositions }));
        effective.onchange = updateDisposition;
        updateDisposition();
      }
      field(form, "note", textField("textarea", 2e3), { inspect: "\u68C0\u9A8C\u53D1\u73B0", contain: "\u904F\u5236\u63AA\u65BD\u53CA\u5904\u7F6E\u8303\u56F4", verify: "\u9A8C\u8BC1\u8BC1\u636E" }[action]);
    }
    bindForm(form, "/inspections/" + row.id + "/actions", () => {
      const data = Object.fromEntries(new FormData(form));
      if (action === "inspect") data.defective_qty = Number(data.defective_qty);
      if (action === "verify") data.effective = data.effective === "yes";
      return { ...data, expected_version: row.version, action };
    }, title);
    return form;
  }
  function render(row) {
    viewSequence++;
    const summary = node("dl");
    summary.className = "qms-summary";
    for (const key of ["product", "stage", "standard", "lot_size", "sample_size", "accept_limit", "defective_qty", "ncr_no", "disposition"]) {
      const term = node("div");
      term.append(node("dt", fields[key]), node("dd", display(key, row[key]) ?? "\u2014"));
      summary.append(term);
    }
    show(row.batch_no + " \xB7 " + states[row.status], summary);
    if (canEdit && nextActions[row.status]) editor.append(actionForm(row));
    editor.append(node("h3", "\u8FFD\u6EAF\u8BB0\u5F55"));
    const history = node("ol");
    for (const event of row.history || []) {
      const item = node("li");
      const at = new Date(event.at).toLocaleString("zh-CN", { hour12: false });
      item.append(node("strong", eventNames[event.action] || states[event.status]), node("small", at + " \xB7 " + event.actor_name));
      for (const [key, value] of Object.entries(event.details || {})) {
        if (fields[key] && value != null) item.append(node("p", fields[key] + "\uFF1A" + display(key, value)));
      }
      history.append(item);
    }
    editor.append(history);
  }
  function searchList() {
    query = search.value.trim();
    page = 1;
    viewSequence++;
    editor.replaceChildren();
    run(refresh);
  }
  filters.onsubmit = (event) => {
    event.preventDefault();
    searchList();
  };
  statusFilter.onchange = searchList;
  run(refresh);
  return () => {
    active = false;
    style.remove();
    root.replaceChildren();
  };
}
export {
  mount
};
