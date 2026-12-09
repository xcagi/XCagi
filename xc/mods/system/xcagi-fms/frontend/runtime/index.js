// xc/mods/xcagi-fms/frontend/src/index.js
var views = {
  dashboard: "\u8D22\u52A1\u603B\u89C8",
  receivables: "\u5E94\u6536\u4E0E\u6536\u6B3E",
  payables: "\u91C7\u8D2D\u5E94\u4ED8",
  transactions: "\u8D22\u52A1\u51ED\u8BC1"
};
var types = {
  receivable: "\u5E94\u6536",
  payable: "\u5E94\u4ED8",
  receipt: "\u6536\u6B3E",
  payment: "\u4ED8\u6B3E",
  revenue: "\u6536\u5165",
  expense: "\u8D39\u7528",
  adjustment: "\u8C03\u6574"
};
var states = {
  pending: "\u5F85\u5904\u7406",
  approved: "\u5DF2\u6279\u51C6",
  confirmed: "\u5DF2\u786E\u8BA4",
  paid: "\u5DF2\u4ED8",
  partial: "\u90E8\u5206\u652F\u4ED8",
  completed: "\u5DF2\u5B8C\u6210",
  cancelled: "\u5DF2\u53D6\u6D88",
  posted: "\u5DF2\u8FC7\u8D26",
  draft: "\u8349\u7A3F",
  received: "\u5DF2\u6536\u8D27"
};
var number = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
var money = (value) => value == null ? "\u2014" : number.format(value);
function el(tag, text) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = String(text);
  return node;
}
function button(text, action) {
  const node = el("button", text);
  node.type = "button";
  node.onclick = action;
  return node;
}
function table(headers, rows) {
  const grid = el("table");
  const header = grid.createTHead().insertRow();
  for (const name of headers) header.append(el("th", name));
  const body = grid.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) tr.append(el("td", value ?? "\u2014"));
  }
  const scroll = el("div");
  scroll.className = "fms-scroll";
  scroll.append(grid);
  return scroll;
}
function dashboard(data) {
  const box = el("div");
  box.append(el("h2", "\u7ECF\u8425\u6982\u51B5"), table(
    ["\u51FA\u8D27\u6536\u5165", "\u91C7\u8D2D\u5DF2\u4ED8\u6210\u672C", "\u6BDB\u5229", "\u6BDB\u5229\u7387", "\u5F53\u524D\u672A\u7ED3\u91C7\u8D2D\u5E94\u4ED8\uFF08\u5168\u671F\uFF09"],
    [[
      money(data.total_revenue),
      money(data.total_cost),
      money(data.gross_profit),
      number.format(data.gross_margin_pct) + "%",
      money(data.total_payable)
    ]]
  ));
  if (data.total_payable === null) {
    box.append(el("p", "\u6709\u672A\u7ED3\u91C7\u8D2D\u5355\u7F3A\u5C11\u5355\u636E\u91D1\u989D\uFF0C\u5E94\u4ED8\u5408\u8BA1\u5F85\u6838\u5BF9\u3002"));
  }
  box.append(el("h2", "\u5DF2\u5B8C\u6210\u7684\u624B\u5DE5\u6536\u4ED8\u6B3E"));
  const rows = Object.entries(data.manual_by_currency).map(([currency, sums]) => [currency, money(sums.receipt), money(sums.payment)]);
  box.append(rows.length ? table(["\u5E01\u79CD", "\u6536\u6B3E", "\u4ED8\u6B3E"], rows) : el("p", "\u6682\u65E0\u5DF2\u5B8C\u6210\u7684\u624B\u5DE5\u6536\u4ED8\u6B3E\u3002"));
  return box;
}
function records(view, data) {
  if (!data.length) return el("p", "\u6682\u65E0\u8BB0\u5F55\u3002");
  if (view === "payables") return table(
    ["\u91C7\u8D2D\u5355\u53F7", "\u4F9B\u5E94\u5546", "\u5355\u636E\u91D1\u989D", "\u5DF2\u4ED8", "\u5F85\u4ED8", "\u8BA2\u5355\u65E5\u671F", "\u72B6\u6001"],
    data.map((r) => [
      r.order_no,
      r.supplier_name,
      money(r.total_amount),
      money(r.paid_amount),
      money(r.outstanding),
      r.order_date,
      states[r.status] || r.status
    ])
  );
  return table(
    ["\u7F16\u53F7", "\u7C7B\u578B", "\u4EA4\u6613\u65B9", "\u5E01\u79CD", "\u91D1\u989D", "\u53D1\u751F\u65E5\u671F", "\u5230\u671F\u65E5", "\u72B6\u6001", "\u6458\u8981"],
    data.map((r) => [
      r.id,
      types[r.transaction_type] || r.transaction_type,
      r.counterparty_name,
      r.currency,
      money(r.amount),
      r.transaction_date?.slice(0, 10),
      r.due_date?.slice(0, 10),
      states[r.status] || r.status,
      r.description
    ])
  );
}
function input(type, attributes = {}) {
  return Object.assign(el("input"), { type }, attributes);
}
function select(items) {
  const control = el("select");
  for (const [value, label] of Object.entries(items)) control.add(new Option(label, value));
  return control;
}
function requestId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = bytes[6] & 15 | 64;
  bytes[8] = bytes[8] & 63 | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}
function mount(root, sdk) {
  const style = el("link");
  style.rel = "stylesheet";
  style.href = new URL("./index.css", import.meta.url).href;
  document.head.append(style);
  const workspace = el("section");
  workspace.className = "fms-workspace";
  const nav = el("nav");
  nav.setAttribute("aria-label", "\u8D22\u52A1\u89C6\u56FE");
  const status = el("p");
  status.setAttribute("role", "status");
  const content = el("section");
  const editor = el("section");
  const periodForm = el("form");
  periodForm.className = "fms-period";
  periodForm.setAttribute("aria-label", "\u4E1A\u52A1\u65E5\u671F\u7B5B\u9009");
  function dateField(label) {
    const field = el("label", label);
    const control = input("date");
    field.append(control);
    periodForm.append(field);
    return control;
  }
  const start = dateField("\u4E1A\u52A1\u8D77\u59CB\u65E5\u671F");
  const end = dateField("\u4E1A\u52A1\u622A\u6B62\u65E5\u671F");
  const apply = el("button", "\u6309\u65E5\u671F\u67E5\u8BE2");
  apply.type = "submit";
  const clear = button("\u6E05\u9664\u65E5\u671F", () => {
    start.value = end.value = "";
    applyPeriod();
  });
  periodForm.append(apply, clear);
  const receipt = el("p");
  receipt.setAttribute("role", "status");
  const create = button("\u767B\u8BB0\u51ED\u8BC1", showEditor);
  create.hidden = true;
  const header = el("header");
  header.append(el("h1", "FMS \u8D22\u52A1\u7BA1\u7406"), create);
  workspace.append(header, nav, periodForm, receipt, editor, status, content);
  root.replaceChildren(workspace);
  let active = true;
  let sequence = 0;
  let current = "dashboard";
  let page = 1;
  let canCreate = false;
  let transactionType = "";
  let startDate = "";
  let endDate = "";
  function applyPeriod() {
    end.setCustomValidity(start.value && end.value && start.value > end.value ? "\u622A\u6B62\u65E5\u671F\u5FC5\u987B\u5927\u4E8E\u6216\u7B49\u4E8E\u8D77\u59CB\u65E5\u671F\u3002" : "");
    if (!periodForm.reportValidity()) return;
    startDate = start.value;
    endDate = end.value;
    page = 1;
    refresh();
  }
  end.oninput = start.oninput = () => end.setCustomValidity("");
  periodForm.onsubmit = (event) => {
    event.preventDefault();
    applyPeriod();
  };
  function setView(view) {
    current = view;
    page = 1;
    return refresh();
  }
  for (const [view, name] of Object.entries(views)) {
    const tab = button(name, () => setView(view));
    tab.dataset.view = view;
    nav.append(tab);
  }
  async function refresh() {
    const ticket = ++sequence;
    for (const tab of nav.querySelectorAll("button")) {
      tab.setAttribute("aria-pressed", String(tab.dataset.view === current));
    }
    status.textContent = "\u6B63\u5728\u8BFB\u53D6" + views[current] + "\u2026";
    content.replaceChildren();
    const params = new URLSearchParams();
    if (current !== "dashboard") {
      params.set("page", String(page));
      params.set("per_page", "20");
    }
    if (startDate) params.set("start_date", startDate);
    if (endDate) params.set("end_date", endDate);
    if (current === "transactions" && transactionType) params.set("transaction_type", transactionType);
    try {
      const res = await sdk.request("/" + current + (params.size ? "?" + params : ""));
      if (!res.ok) throw Error();
      const result = await res.json();
      if (!active || ticket !== sequence) return;
      if (result.success !== true) throw Error();
      if (current === "dashboard") {
        content.append(dashboard(result.data));
        canCreate = result.permissions?.create === true;
        create.hidden = !canCreate || editor.hasChildNodes();
      } else {
        content.append(el("h2", views[current]));
        if (current === "transactions") {
          const filter = select({ "": "\u5168\u90E8\u7C7B\u578B", ...types });
          filter.setAttribute("aria-label", "\u51ED\u8BC1\u7C7B\u578B\u7B5B\u9009");
          filter.value = transactionType;
          filter.onchange = () => {
            transactionType = filter.value;
            setView(current);
          };
          content.append(filter);
        }
        content.append(records(current, result.data));
        const paging = el("footer");
        const previous = button("\u4E0A\u4E00\u9875", () => {
          page--;
          refresh();
        });
        const next = button("\u4E0B\u4E00\u9875", () => {
          page++;
          refresh();
        });
        previous.disabled = page <= 1;
        next.disabled = page * result.per_page >= result.total;
        paging.append(previous, el("span", "\u7B2C " + page + " \u9875\uFF0C\u5171 " + result.total + " \u6761"), next);
        content.append(paging);
      }
      status.textContent = "";
    } catch {
      if (!active || ticket !== sequence) return;
      if (current === "dashboard") {
        canCreate = false;
        create.hidden = true;
      }
      status.textContent = "\u8BFB\u53D6\u5931\u8D25\uFF0C\u8BF7\u68C0\u67E5\u8FDE\u63A5\u548C\u8D22\u52A1\u6743\u9650\u3002";
      content.replaceChildren(button("\u91CD\u65B0\u8BFB\u53D6", refresh));
    }
  }
  function closeEditor() {
    editor.replaceChildren();
    create.hidden = !canCreate;
  }
  function showEditor() {
    if (!canCreate || editor.hasChildNodes()) return;
    const id = requestId();
    receipt.textContent = "";
    create.hidden = true;
    const form = el("form");
    const fields = el("fieldset");
    fields.append(el("legend", "\u767B\u8BB0\u624B\u5DE5\u51ED\u8BC1"));
    function field(label, control) {
      const wrapper = el("label", label);
      control.setAttribute("aria-label", label);
      wrapper.append(control);
      fields.append(wrapper);
      return control;
    }
    const type = field("\u51ED\u8BC1\u7C7B\u578B", select(types));
    const voucherStatus = field("\u4E1A\u52A1\u72B6\u6001", select({ pending: "\u5F85\u5904\u7406", completed: "\u5DF2\u5B8C\u6210" }));
    const amount = field("\u91D1\u989D", input("number", { required: true, min: "0.01", max: "9999999999.99", step: "0.01" }));
    const currency = field("\u5E01\u79CD", input("text", { value: "CNY", required: true, pattern: "[A-Za-z]{3}", maxLength: 3 }));
    const party = field("\u4EA4\u6613\u65B9", input("text", { maxLength: 128 }));
    const due = field("\u5230\u671F\u65E5", input("date"));
    const description = field("\u6458\u8981", input("text", { maxLength: 500 }));
    const save = el("button", "\u63D0\u4EA4\u51ED\u8BC1");
    save.type = "submit";
    fields.append(save, button("\u53D6\u6D88", closeEditor));
    form.append(fields);
    editor.replaceChildren(form);
    type.focus();
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (fields.disabled || !form.reportValidity()) return;
      fields.disabled = true;
      receipt.textContent = "\u6B63\u5728\u63D0\u4EA4\u51ED\u8BC1\u2026";
      const payload = { request_id: id, transaction_type: type.value, status: voucherStatus.value, amount: amount.value, currency: currency.value.toUpperCase() };
      if (party.value.trim()) payload.counterparty_name = party.value.trim();
      if (description.value.trim()) payload.description = description.value.trim();
      if (due.value) payload.due_date = due.value;
      try {
        const res = await sdk.request("/transactions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
        const body = await res.json();
        if (!active) return;
        const task = body.task_id || body.run_id || body.request_id || id;
        if (body.reconciliation_required || body.requires_reconciliation || body.outcome === "unknown") {
          receipt.textContent = "\u63D0\u4EA4\u7ED3\u679C\u5F85\u6838\u5BF9\u3002\u8BF7\u6309\u6807\u8BC6 " + task + " \u67E5\u8BE2\u539F\u4EFB\u52A1\u3002";
        } else if (body.pending_approval || body.error_code === "approval_required") {
          const approval = body.approval_request_id ? "\u5BA1\u6279\u8BF7\u6C42\u53F7 " + body.approval_request_id + "\u3002" : "";
          receipt.textContent = "\u51ED\u8BC1\u7B49\u5F85\u5BA1\u6279\uFF0C\u8BF7\u5728\u5BBF\u4E3B\u300C\u5BA1\u6279\u4E2D\u5FC3\u300D\u67E5\u770B\u5F85\u529E\u3002" + approval + "\u4EFB\u52A1\u6807\u8BC6 " + task;
        } else if (res.status === 202) {
          receipt.textContent = "\u8BF7\u6C42\u5DF2\u53D7\u7406\uFF0C\u7B49\u5F85\u6267\u884C\u7ED3\u679C\u3002\u4EFB\u52A1\u6807\u8BC6 " + task;
        } else if (res.status === 200 && body.success === true) {
          receipt.textContent = "\u5DF2\u767B\u8BB0\u51ED\u8BC1\u3002" + (body.data?.id ? "\u51ED\u8BC1\u7F16\u53F7 " + body.data.id : "\u4EFB\u52A1\u6807\u8BC6 " + task);
          closeEditor();
          transactionType = "";
          startDate = endDate = start.value = end.value = "";
          end.setCustomValidity("");
          await setView("transactions");
          return;
        } else if (res.status === 422 || res.status === 400 && body.execution_status === "not_started") {
          receipt.textContent = "\u8BF7\u6C42\u672A\u6267\u884C\uFF0C\u8BF7\u68C0\u67E5\u51ED\u8BC1\u5B57\u6BB5\u540E\u91CD\u65B0\u63D0\u4EA4\u3002";
          fields.disabled = false;
          return;
        } else if (res.status === 401 || res.status === 403) {
          receipt.textContent = "\u5F53\u524D\u8D26\u53F7\u65E0\u6743\u767B\u8BB0\u51ED\u8BC1\u3002";
          canCreate = false;
        } else {
          receipt.textContent = "\u672A\u53D6\u5F97\u6210\u529F\u56DE\u6267\uFF0C\u8BF7\u6309\u6807\u8BC6 " + task + " \u6838\u5BF9\u539F\u4EFB\u52A1\u3002";
        }
      } catch {
        if (!active) return;
        receipt.textContent = "\u8FDE\u63A5\u4E2D\u65AD\uFF0C\u63D0\u4EA4\u7ED3\u679C\u5F85\u6838\u5BF9\u3002\u8BF7\u6C42\u6807\u8BC6 " + id;
      }
      closeEditor();
    };
  }
  refresh();
  return () => {
    active = false;
    style.remove();
    root.replaceChildren();
  };
}
export {
  mount
};
