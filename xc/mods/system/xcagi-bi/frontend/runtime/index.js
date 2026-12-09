// xc/mods/xcagi-bi/frontend/src/index.js
var states = { unpaid: "\u672A\u6536\u6B3E", partial: "\u90E8\u5206\u6536\u6B3E", paid: "\u5DF2\u6536\u6B3E", refunded: "\u5DF2\u9000\u6B3E" };
var pageSize = 25;
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function action(text, onClick) {
  const button = el("button", text);
  button.type = "button";
  button.onclick = onClick;
  return button;
}
function table(headers, rows) {
  const grid = el("table");
  const headings = grid.createTHead().insertRow();
  for (const label of headers) {
    const th = el("th", label);
    th.scope = "col";
    headings.append(th);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) {
      tr.insertCell().append(value ?? "\u2014");
    }
  }
  const frame = el("div", null, "bi-scroll");
  frame.append(grid);
  return frame;
}
function inputField(form, name, label, type, value) {
  const field = el("label", label);
  const input = el("input");
  Object.assign(input, { type, value, name, required: true });
  field.append(input);
  form.append(field);
  return input;
}
function localDate(date) {
  return [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0")
  ].join("-");
}
var ReportError = class extends Error {
};
async function read(sdk, endpoint, params) {
  const response = await sdk.request(endpoint + "?" + new URLSearchParams(params));
  if (response.ok) return response;
  if (response.status === 401) throw new ReportError("\u767B\u5F55\u5DF2\u8FC7\u671F\uFF0C\u8BF7\u91CD\u65B0\u767B\u5F55\u3002");
  if (response.status === 403) throw new ReportError("\u5F53\u524D\u8D26\u53F7\u65E0\u6743\u8BFB\u53D6\u6B64\u6570\u636E\u3002");
  if (response.status === 422 || response.status === 400) throw new ReportError("\u8BF7\u68C0\u67E5\u65E5\u671F\u8303\u56F4\u548C\u5E01\u79CD\u3002");
  throw new ReportError("\u670D\u52A1\u6682\u65F6\u65E0\u6CD5\u8BFB\u53D6\u6570\u636E\uFF0C\u8BF7\u7A0D\u540E\u91CD\u8BD5\u3002");
}
function reason(error) {
  return error instanceof ReportError ? error.message : "\u65E0\u6CD5\u8BFB\u53D6\u6570\u636E\uFF0C\u8BF7\u68C0\u67E5\u8FDE\u63A5\u540E\u91CD\u8BD5\u3002";
}
function metric(label, value) {
  const card = el("div", null, "bi-metric");
  card.append(el("dt", label), el("dd", value));
  return card;
}
function mount(root, sdk) {
  const style = el("link");
  style.rel = "stylesheet";
  style.href = new URL("./index.css", import.meta.url).href;
  document.head.append(style);
  const view = el("section", null, "xcagi-bi");
  const form = el("form", null, "bi-filters");
  const today = /* @__PURE__ */ new Date();
  const start = inputField(form, "start_date", "\u786E\u8BA4\u65E5\u671F\u8D77", "date", localDate(new Date(today.getFullYear(), today.getMonth(), 1)));
  const end = inputField(form, "end_date", "\u786E\u8BA4\u65E5\u671F\u6B62", "date", localDate(today));
  const currency = inputField(form, "currency", "\u5E01\u79CD", "text", "CNY");
  Object.assign(currency, { maxLength: 3, pattern: "[A-Za-z]{3}", title: "\u4E09\u4F4D\u5E01\u79CD\u4EE3\u7801\uFF0C\u5982 CNY\u3001USD" });
  const submit = el("button", "\u67E5\u8BE2");
  submit.type = "submit";
  form.append(submit);
  const status = el("p");
  status.setAttribute("role", "status");
  const report = el("div");
  const detail = el("section", null, "bi-detail");
  detail.setAttribute("aria-live", "polite");
  view.append(el("h1", "BI \u5546\u4E1A\u667A\u80FD\u5206\u6790"), form, status, report, detail);
  root.replaceChildren(view);
  let reportId = 0;
  let detailId = 0;
  const current = (id) => !sdk.signal.aborted && id === reportId;
  async function loadOrders(filters, title, version, page = 1) {
    const run = ++detailId;
    const heading = el("h2", title);
    detail.replaceChildren(heading, el("p", "\u6B63\u5728\u8BFB\u53D6\u8BA2\u5355\u660E\u7EC6\u2026"));
    try {
      const response = await read(sdk, "/orders", { ...filters, page, page_size: pageSize });
      const result = await response.json();
      if (!current(version) || run !== detailId) return;
      detail.replaceChildren(heading);
      if (!result.total) {
        detail.append(el("p", "\u6B64\u8303\u56F4\u5185\u6CA1\u6709\u8BA2\u5355\u3002"));
        return;
      }
      const pages = Math.ceil(result.total / result.page_size);
      const rows = result.items.map((row) => [
        row.order_no,
        row.date,
        row.customer_name,
        states[row.payment_state],
        row.order_amount,
        row.paid_amount
      ]);
      detail.append(table(["\u8BA2\u5355\u53F7", "\u786E\u8BA4\u65E5", "\u5BA2\u6237", "\u6536\u6B3E\u72B6\u6001", "\u8BA2\u5355\u989D", "\u7D2F\u8BA1\u5DF2\u6536"], rows));
      const pager = el("div", null, "bi-actions");
      if (page > 1) pager.append(action("\u4E0A\u4E00\u9875", () => loadOrders(filters, title, version, page - 1)));
      pager.append(el("span", "\u7B2C " + page + " / " + pages + " \u9875 \xB7 \u5171 " + result.total + " \u7B14"));
      if (page < pages) pager.append(action("\u4E0B\u4E00\u9875", () => loadOrders(filters, title, version, page + 1)));
      detail.append(pager);
    } catch (error) {
      if (current(version) && run === detailId) {
        detail.replaceChildren(heading, el("p", reason(error)), action("\u91CD\u8BD5\u660E\u7EC6", () => loadOrders(filters, title, version, page)));
      }
    }
  }
  async function download(filters, version, button) {
    button.disabled = true;
    status.textContent = "\u6B63\u5728\u751F\u6210 CSV\u2026";
    try {
      const response = await read(sdk, "/export", filters);
      const blob = await response.blob();
      if (!current(version)) return;
      const url = URL.createObjectURL(blob);
      const link = el("a");
      link.href = url;
      link.download = "bi-" + filters.start_date + "-" + filters.end_date + "-" + filters.currency + ".csv";
      view.append(link);
      try {
        link.click();
      } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1e3);
      }
      status.textContent = "\u5DF2\u751F\u6210\u6C47\u603B CSV\u3002";
    } catch (error) {
      if (current(version)) status.textContent = reason(error);
    } finally {
      button.disabled = false;
    }
  }
  function show(result, version) {
    const { start_date, end_date, currency: currency2, kpis } = result;
    const filters = { start_date, end_date, currency: currency2 };
    const overview = el("div", null, "bi-heading");
    overview.append(el("h2", "\u8BA2\u5355\u7ECF\u8425\u6982\u89C8"), el("span", start_date + " \u81F3 " + end_date + " \xB7 " + currency2));
    const actions = el("div", null, "bi-actions");
    if (result.can_drilldown && kpis.order_count > 0) {
      actions.append(action("\u67E5\u770B\u5168\u90E8\u8BA2\u5355", () => loadOrders(filters, "\u5168\u90E8\u8BA2\u5355 \xB7 " + currency2, version)));
    }
    if (result.can_export) {
      const button = action("\u5BFC\u51FA\u6C47\u603B CSV", () => download(filters, version, button));
      actions.append(button);
    }
    const cards = el("dl", null, "bi-metrics");
    cards.append(
      metric("\u8BA2\u5355\u6570", kpis.order_count),
      metric("\u8BA2\u5355\u989D \xB7 " + currency2, kpis.order_amount),
      metric("\u7D2F\u8BA1\u5DF2\u6536 \xB7 " + currency2, kpis.paid_amount)
    );
    report.append(overview, cards, el("p", "\u6309\u8BA2\u5355\u786E\u8BA4\u65E5\u7EDF\u8BA1\uFF0C\u6392\u9664\u8865\u8D27\u548C\u9000\u8D27\u5B50\u5355\u3002\u7D2F\u8BA1\u5DF2\u6536\u4E3A\u6240\u9009\u8BA2\u5355\u622A\u81F3\u67E5\u8BE2\u65F6\u7684\u5DF2\u6536\u91D1\u989D\u3002", "bi-note"), actions);
    if (!kpis.order_count) {
      report.append(el("p", "\u6240\u9009\u65E5\u671F\u548C\u5E01\u79CD\u6CA1\u6709\u7B26\u5408\u6761\u4EF6\u7684\u8BA2\u5355\u3002"));
      return;
    }
    function dimension(label, match, count) {
      return result.can_drilldown && count > 0 ? action(label, () => loadOrders({ ...filters, ...match }, label + " \xB7 \u8BA2\u5355\u660E\u7EC6 \xB7 " + currency2, version)) : label;
    }
    const groups = el("div", null, "bi-groups");
    const trend = el("section");
    const maxOrders = Math.max(1, ...result.trend.map((row) => row.order_count));
    const days = result.trend.map((row) => {
      const count = el("span", String(row.order_count), "bi-count");
      const meter = el("meter");
      meter.setAttribute("aria-hidden", "true");
      meter.min = 0;
      meter.max = maxOrders;
      meter.value = row.order_count;
      count.append(meter);
      return [dimension(row.date, { start_date: row.date, end_date: row.date }, row.order_count), count, row.order_amount, row.paid_amount];
    });
    trend.append(el("h3", "\u6BCF\u65E5\u8D8B\u52BF"), table(["\u786E\u8BA4\u65E5", "\u8BA2\u5355\u6570", "\u8BA2\u5355\u989D", "\u7D2F\u8BA1\u5DF2\u6536"], days));
    const breakdown = el("section");
    breakdown.append(el("h3", "\u6536\u6B3E\u72B6\u6001\u5206\u5E03"), table(["\u6536\u6B3E\u72B6\u6001", "\u8BA2\u5355\u6570", "\u8BA2\u5355\u989D", "\u7D2F\u8BA1\u5DF2\u6536"], result.breakdown.map((row) => [
      dimension(states[row.payment_state] ?? row.payment_state, { payment_state: row.payment_state }, row.order_count),
      row.order_count,
      row.order_amount,
      row.paid_amount
    ])));
    groups.append(trend, breakdown);
    report.append(groups);
  }
  async function query() {
    const version = ++reportId;
    report.replaceChildren();
    detail.replaceChildren();
    currency.value = currency.value.trim().toUpperCase();
    if (!form.checkValidity() || end.value < start.value || end.valueAsNumber - start.valueAsNumber >= 366 * 864e5) {
      status.textContent = "\u8BF7\u9009\u62E9\u8FDE\u7EED 1 \u81F3 366 \u5929\uFF0C\u5E76\u586B\u5199\u4E09\u4F4D\u5E01\u79CD\u4EE3\u7801\u3002";
      return;
    }
    status.textContent = "\u6B63\u5728\u8BFB\u53D6\u7ECF\u8425\u6570\u636E\u2026";
    try {
      const response = await read(sdk, "/report", { start_date: start.value, end_date: end.value, currency: currency.value });
      const result = await response.json();
      if (!current(version)) return;
      status.textContent = "";
      show(result, version);
    } catch (error) {
      if (current(version)) status.textContent = reason(error);
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    void query();
  };
  void query();
  return () => {
    ++reportId;
    style.remove();
    root.replaceChildren();
  };
}
export {
  mount
};
