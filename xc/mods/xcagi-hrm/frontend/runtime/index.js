// xc/mods/xcagi-hrm/frontend/src/index.js
var states = { active: "\u5728\u804C", departed: "\u5DF2\u79BB\u804C" };
var actions = { onboard: "\u5165\u804C", transfer: "\u8C03\u5C97", offboard: "\u79BB\u804C" };
var pageSize = 30;
function el(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}
function button(text, onClick, className) {
  const element = el("button", text, className);
  element.type = "button";
  element.onclick = onClick;
  return element;
}
function group(tag, className, ...children) {
  const element = el(tag, null, className);
  element.append(...children);
  return element;
}
function table(headers, rows) {
  const head = group("tr", "", ...headers.map((title) => el("th", title)));
  const body = el("tbody");
  for (const cells of rows) {
    const tr = el("tr");
    for (const value of cells) tr.append(group("td", "", value || "\u2014"));
    body.append(tr);
  }
  return group("div", "hrm-table", group("table", "", group("thead", "", head), body));
}
function labelledInput(container, name, value, multiline = false) {
  const input = el(multiline ? "textarea" : "input");
  input.required = true;
  input.maxLength = multiline ? 500 : 100;
  input.value = value || "";
  container.append(group("label", "", name, input));
  return input;
}
function notice(target, message, error = false) {
  target.setAttribute("role", error ? "alert" : "status");
  target.textContent = message;
}
function mount(root, sdk) {
  const style = el("link");
  style.rel = "stylesheet";
  style.href = new URL("./index.css", import.meta.url).href;
  document.head.append(style);
  const title = el("h1", "\u4EBA\u529B\u8D44\u6E90\u7BA1\u7406");
  const add = button("\u767B\u8BB0\u5165\u804C", () => edit("onboard"), "hrm-primary");
  add.hidden = true;
  const summary = el("dl", null, "hrm-metrics");
  const summaryNotice = el("p", "", "hrm-feedback");
  const departments = el("details");
  departments.append(el("summary", "\u67E5\u770B\u90E8\u95E8\u4EBA\u6570"));
  const departmentList = el("div");
  departments.append(departmentList);
  const query = el("input");
  query.type = "search";
  query.maxLength = 200;
  query.placeholder = "\u59D3\u540D\u3001\u5DE5\u53F7\u3001\u90E8\u95E8\u6216\u5C97\u4F4D";
  query.setAttribute("aria-label", "\u641C\u7D22\u5458\u5DE5");
  const status = el("select");
  status.setAttribute("aria-label", "\u5728\u804C\u72B6\u6001");
  for (const [value, label] of Object.entries({ all: "\u5168\u90E8\u72B6\u6001", ...states })) {
    status.append(new Option(label, value));
  }
  const search = el("button", "\u67E5\u8BE2");
  const filters = group("form", "hrm-toolbar", query, status, search);
  const list = el("div");
  const listNotice = el("p", "", "hrm-feedback");
  const master = group("section", "", el("h2", "\u5458\u5DE5\u82B1\u540D\u518C"), filters, listNotice, list);
  const detail = el("section");
  detail.hidden = true;
  const feedback = el("p", "", "hrm-feedback");
  const refresh = button("\u5237\u65B0", () => {
    closeDetail();
    loadDirectory();
  });
  const view = group(
    "div",
    "hrm-workspace",
    group("header", "", title, group("div", "hrm-controls", refresh, add)),
    summaryNotice,
    summary,
    departments,
    feedback,
    master,
    detail
  );
  root.replaceChildren(view);
  let mounted = true;
  let canManage = false;
  let listSeq = 0;
  let directorySeq = 0;
  let detailSeq = 0;
  let page = 1;
  let searchTerm = "";
  const live = () => mounted && !sdk.signal.aborted;
  async function request(path, payload) {
    let response;
    try {
      response = await sdk.request(path, payload && {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
    } catch {
      throw new Error(payload ? "\u672A\u6536\u5230\u63D0\u4EA4\u56DE\u6267\u3002\u53EF\u4FDD\u7559\u539F\u8868\u5355\u91CD\u8BD5\uFF0C\u6216\u5237\u65B0\u82B1\u540D\u518C\u6838\u5BF9\u3002" : "\u8FDE\u63A5\u4E2D\u65AD\uFF0C\u8BF7\u5237\u65B0\u91CD\u8BD5\u3002");
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok || body.success !== true || body.data == null) {
      const message = response.status < 500 && typeof body.detail === "string" ? body.detail : "";
      throw new Error(message || "\u672A\u80FD\u53D6\u5F97\u6709\u6548\u56DE\u6267\uFF0C\u8BF7\u5237\u65B0\u6838\u5BF9\u3002");
    }
    return body.data;
  }
  function closeDetail() {
    detailSeq++;
    detail.hidden = true;
    detail.replaceChildren();
  }
  function showDetail(...contents) {
    detail.replaceChildren(...contents);
    detail.hidden = false;
    detail.tabIndex = -1;
    detail.focus();
  }
  async function loadDirectory() {
    const seq = ++directorySeq;
    canManage = false;
    add.hidden = true;
    summary.replaceChildren();
    departmentList.replaceChildren();
    notice(summaryNotice, "\u6B63\u5728\u8BFB\u53D6\u7EC4\u7EC7\u6982\u51B5\u2026");
    loadList();
    try {
      const [counts, org] = await Promise.all([request("/summary"), request("/departments")]);
      if (!live() || seq !== directorySeq) return;
      for (const [field, label] of [["active", "\u5728\u804C"], ["departed", "\u5DF2\u79BB\u804C"], ["departments", "\u90E8\u95E8"]]) {
        summary.append(group("div", "", el("dt", label), el("dd", counts[field])));
      }
      departmentList.append(org.items.length ? table(["\u90E8\u95E8", "\u5728\u804C\u4EBA\u6570"], org.items.map((row) => [row.department, String(row.employee_count)])) : el("p", "\u6682\u65E0\u90E8\u95E8\u8BB0\u5F55\u3002"));
      canManage = counts.can_manage === true;
      add.hidden = !canManage;
      for (const control of detail.querySelectorAll(".hrm-manage")) control.hidden = !canManage;
      notice(summaryNotice, "");
    } catch (error) {
      if (live() && seq === directorySeq) notice(summaryNotice, "\u7EC4\u7EC7\u6982\u51B5\u8BFB\u53D6\u5931\u8D25\u3002" + error.message, true);
    }
  }
  async function loadList() {
    const seq = ++listSeq;
    notice(listNotice, "\u6B63\u5728\u8BFB\u53D6\u82B1\u540D\u518C\u2026");
    list.replaceChildren();
    try {
      const params = new URLSearchParams({ q: searchTerm, status: status.value, page, page_size: pageSize });
      const result = await request("/employees?" + params);
      if (!live() || seq !== listSeq) return;
      if (page > 1 && !result.items.length) {
        page = Math.max(1, Math.ceil(result.total / pageSize));
        if (page < Number(params.get("page"))) {
          loadList();
          return;
        }
      }
      const previous = button("\u4E0A\u4E00\u9875", () => {
        closeDetail();
        page--;
        loadList();
      });
      const next = button("\u4E0B\u4E00\u9875", () => {
        closeDetail();
        page++;
        loadList();
      });
      previous.disabled = page <= 1;
      next.disabled = page * pageSize >= result.total;
      const rows = result.items.map((row) => [
        button(row.employee_name || "\u67E5\u770B\u6863\u6848", () => open(row), "hrm-link"),
        row.employee_no,
        row.department,
        row.position,
        states[row.status] || row.status
      ]);
      list.append(
        rows.length ? table(["\u59D3\u540D", "\u5DE5\u53F7", "\u90E8\u95E8", "\u5C97\u4F4D", "\u72B6\u6001"], rows) : el("p", "\u6CA1\u6709\u7B26\u5408\u6761\u4EF6\u7684\u5458\u5DE5\u3002"),
        group("div", "hrm-pagination hrm-controls", previous, el("span", "\u7B2C " + page + " \u9875\uFF0C\u5171 " + result.total + " \u4EBA"), next)
      );
      notice(listNotice, "");
    } catch (error) {
      if (live() && seq === listSeq) notice(listNotice, "\u82B1\u540D\u518C\u8BFB\u53D6\u5931\u8D25\u3002" + error.message, true);
    }
  }
  async function open(row) {
    const seq = ++detailSeq;
    const line = [row.employee_no, row.department, row.position, states[row.status]].filter(Boolean).join(" \xB7 ");
    const history = el("div");
    notice(history, "\u6B63\u5728\u8BFB\u53D6\u8BB0\u5F55\u2026");
    const controls = group("div", "hrm-controls", button("\u5173\u95ED", closeDetail));
    if (row.status === "active") {
      for (const action of ["offboard", "transfer"]) {
        const change = button("\u767B\u8BB0" + actions[action], () => edit(action, row), "hrm-manage");
        change.hidden = !canManage;
        controls.prepend(change);
      }
    }
    showDetail(group("header", "", el("h2", row.employee_name), controls), el("p", line), el("h3", "\u4EBA\u4E8B\u53D8\u52A8\u8BB0\u5F55"), history);
    try {
      const result = await request("/employees/" + row.id + "/history");
      if (!live() || seq !== detailSeq) return;
      history.replaceChildren();
      const timeline = el("ol");
      for (const record of result.items) {
        const at = new Date(record.occurred_at);
        const when = Number.isNaN(at.getTime()) ? record.occurred_at : at.toLocaleString();
        const assignment = [record.department, record.position].filter(Boolean).join(" / ");
        const prior = record.action === "transfer" && record.before;
        const movement = prior ? [prior.department, prior.position].filter(Boolean).join(" / ") + " \u2192 " + assignment : assignment;
        timeline.append(group(
          "li",
          "",
          el("strong", (actions[record.action] || record.action) + " \xB7 " + when),
          el("p", [movement, record.reason, record.actor].filter(Boolean).join(" \xB7 "))
        ));
      }
      history.append(result.items.length ? timeline : el("p", "\u6682\u65E0\u5DF2\u767B\u8BB0\u7684\u4EBA\u4E8B\u53D8\u52A8\u3002"));
    } catch (error) {
      if (live() && seq === detailSeq) notice(history, "\u5386\u53F2\u8BB0\u5F55\u8BFB\u53D6\u5931\u8D25\u3002" + error.message, true);
    }
  }
  function edit(action, row) {
    if (!canManage) return;
    const seq = ++detailSeq;
    const form = el("form");
    const fields = el("fieldset");
    const grid = el("div", null, "hrm-grid");
    const controls = {};
    if (action === "onboard") {
      controls.employee_name = labelledInput(grid, "\u59D3\u540D");
      controls.employee_no = labelledInput(grid, "\u5DE5\u53F7");
    }
    if (action !== "offboard") {
      controls.department = labelledInput(grid, action === "transfer" ? "\u65B0\u90E8\u95E8" : "\u90E8\u95E8", row?.department);
      controls.position = labelledInput(grid, action === "transfer" ? "\u65B0\u5C97\u4F4D" : "\u5C97\u4F4D", row?.position);
    }
    controls.reason = labelledInput(grid, "\u767B\u8BB0\u4E8B\u7531", "", true);
    const confirmed = el("input");
    confirmed.type = "checkbox";
    confirmed.required = true;
    const consent = group("label", "hrm-confirm", confirmed, "\u6211\u5DF2\u6838\u5BF9\u5E76\u786E\u8BA4\u8FD9\u9879" + actions[action] + "\u51B3\u5B9A");
    const cancel = button("\u53D6\u6D88", () => row ? open(row) : closeDetail());
    const save = el("button", "\u4FDD\u5B58" + actions[action] + "\u8BB0\u5F55", "hrm-primary");
    const message = el("p", "", "hrm-feedback");
    fields.append(grid, consent, group("div", "hrm-controls", save, cancel));
    form.append(fields, message);
    const heading = "\u767B\u8BB0" + actions[action] + (row ? " \xB7 " + row.employee_name + "\uFF08" + row.employee_no + "\uFF09" : "");
    showDetail(el("h2", heading), form);
    let submitting = false;
    let lastBody = "";
    let requestId = "";
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (submitting || !form.reportValidity() || !canManage) return;
      const payload = Object.fromEntries(Object.entries(controls).map(([key, input]) => [key, input.value.trim()]));
      if (Object.values(payload).some((value) => !value)) {
        notice(message, "\u8BF7\u586B\u5199\u5B8C\u6574\u8D44\u6599\u3002", true);
        return;
      }
      if (row) payload.revision = row.revision;
      payload.confirmed = confirmed.checked;
      const body = JSON.stringify(payload);
      if (body !== lastBody) {
        requestId = crypto.randomUUID();
        lastBody = body;
      }
      submitting = true;
      fields.disabled = true;
      notice(message, "\u6B63\u5728\u63D0\u4EA4\u2026");
      try {
        await request(row ? "/employees/" + row.id + "/" + action : "/employees", { ...payload, request_id: requestId });
        if (!live()) return;
        notice(feedback, heading + "\u5DF2\u4FDD\u5B58\u3002");
        if (seq === detailSeq) closeDetail();
        loadDirectory();
      } catch (error) {
        if (live() && seq === detailSeq) notice(message, error.message, true);
      } finally {
        fields.disabled = false;
        submitting = false;
      }
    };
  }
  function applyFilters() {
    closeDetail();
    page = 1;
    searchTerm = query.value.trim();
    loadList();
  }
  filters.onsubmit = (event) => {
    event.preventDefault();
    applyFilters();
  };
  status.onchange = applyFilters;
  loadDirectory();
  return () => {
    mounted = false;
    style.remove();
    root.replaceChildren();
  };
}
export {
  mount
};
