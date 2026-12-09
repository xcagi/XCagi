// xc/mods/xcagi-wms/frontend/src/counts.js
function element(tag, text) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = String(text);
  return node;
}
function control(parent, label, input2) {
  const wrapper = element("label", label + " ");
  wrapper.append(input2);
  parent.append(wrapper);
  return input2;
}
function button(text, action) {
  const item = element("button", text);
  item.type = "button";
  item.onclick = action;
  return item;
}
function directory(select2, rows, placeholder) {
  select2.replaceChildren(new Option(placeholder, ""));
  for (const row of rows) {
    select2.add(new Option([row.code, row.name].filter(Boolean).join(" \xB7 "), String(row.id)));
  }
}
var countErrors = {
  inventory_count_stale: "\u5E93\u5B58\u5DF2\u53D1\u751F\u53D8\u5316\uFF0C\u8BF7\u91CD\u65B0\u9884\u89C8\u3002",
  inventory_reservation_conflict: "\u5B9E\u76D8\u6570\u91CF\u4F4E\u4E8E\u5DF2\u9884\u7559\u91CF\uFF0C\u8BF7\u5148\u6838\u5BF9\u51BB\u7ED3\u5E93\u5B58\u3002",
  inventory_ledger_inconsistent: "\u539F\u5E93\u5B58\u53F0\u8D26\u4E0D\u5E73\u8861\uFF0C\u8BF7\u5148\u5BF9\u8D26\u3002"
};
function mountCounts(root, sdk) {
  let active = true;
  let listRequest = 0;
  let locationRequest = 0;
  let draft = 0;
  let page = 1;
  const filters = element("form");
  const warehouse = control(filters, "\u4ED3\u5E93", element("select"));
  const location = control(filters, "\u5E93\u4F4D", element("select"));
  const search = control(filters, "\u5546\u54C1\u540D\u79F0\u6216 SKU", element("input"));
  search.maxLength = 200;
  filters.append(element("button", "\u67E5\u8BE2\u5E93\u5B58"));
  directory(warehouse, [], "\u5168\u90E8\u4ED3\u5E93");
  directory(location, [], "\u5168\u90E8\u5E93\u4F4D");
  location.disabled = true;
  const message = element("p");
  message.setAttribute("role", "status");
  const list = element("div");
  const detail = element("section");
  root.replaceChildren(filters, message, list, detail);
  const live = () => active && !sdk.signal.aborted;
  function dispose() {
    active = false;
    root.replaceChildren();
  }
  async function request(path, body) {
    const res = await sdk.request(path, body ? {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    } : {});
    if (res.status === 401 || res.status === 403) {
      if (live()) {
        dispose();
        root.append(element("p", "\u4ED3\u50A8\u6743\u9650\u5DF2\u53D8\u66F4\uFF0C\u8BF7\u91CD\u65B0\u8FDB\u5165\u5DE5\u4F5C\u53F0\u3002"));
      }
      throw Error("\u6743\u9650\u5DF2\u53D8\u66F4");
    }
    const data = await res.json();
    if (!res.ok || data.success === false || data.pending_approval || data.reconciliation_required) {
      let problem = countErrors[data.error_code] || countErrors[data.detail];
      if (!problem) problem = data.message || typeof data.detail === "string" && data.detail || "\u8BFB\u53D6\u5931\u8D25\uFF0C\u8BF7\u6838\u5BF9\u540E\u91CD\u8BD5\u3002";
      const id = data.task_id || data.approval_request_id;
      throw Error(id ? problem + "\uFF08\u4EFB\u52A1\u6216\u5BA1\u6279\u5355 " + id + "\uFF09" : problem);
    }
    return data;
  }
  function openCount(stock) {
    const version = ++draft;
    const current = () => live() && version === draft;
    const form = element("form");
    const amount = control(form, "\u5B9E\u76D8\u6570\u91CF", element("input"));
    amount.required = true;
    amount.inputMode = "decimal";
    amount.pattern = "[0-9]{1,14}([.][0-9]{1,4})?";
    const preview = element("button", "\u9884\u89C8\u5DEE\u5F02");
    const review = element("div");
    form.append(preview);
    detail.replaceChildren(
      element("h3", "\u76D8\u70B9 " + stock.product_name),
      element("p", [stock.warehouse_name, stock.location_code || "\u672A\u5206\u914D\u5E93\u4F4D", stock.batch_no || "\u65E0\u6279\u6B21"].join(" \xB7 ")),
      form,
      review
    );
    let previewVersion = 0;
    amount.oninput = () => {
      previewVersion++;
      review.replaceChildren();
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      const attempt = ++previewVersion;
      const actual = amount.value;
      review.replaceChildren();
      message.textContent = "";
      preview.disabled = true;
      try {
        const row = await request("/stock/" + stock.id + "/count-preview", { actual_quantity: actual });
        if (!current() || attempt !== previewVersion) return;
        const receiptKey = crypto.randomUUID();
        const confirm = button("\u786E\u8BA4\u76D8\u70B9\u5E76\u63D0\u4EA4 ERP", async () => {
          if (confirm.disabled || !current() || attempt !== previewVersion) return;
          confirm.disabled = preview.disabled = amount.disabled = true;
          try {
            const response = await request("/stock/" + stock.id + "/count", {
              actual_quantity: actual,
              baseline_version: row.baseline_version,
              request_id: receiptKey
            });
            if (!current()) return;
            if (response.success !== true) throw Error("\u5C1A\u65E0 ERP \u6210\u529F\u56DE\u6267\uFF0C\u8BF7\u6838\u5BF9\u539F\u4EFB\u52A1\u3002");
            message.textContent = "ERP \u5DF2\u786E\u8BA4\u76D8\u70B9\u3002";
            await refresh();
          } catch (err) {
            if (current()) {
              message.textContent = err.message;
              confirm.disabled = preview.disabled = amount.disabled = false;
            }
          }
        });
        review.append(element("p", "\u8D26\u9762\u6570\u91CF " + row.book_quantity + "\uFF0C\u5B9E\u76D8 " + actual + "\uFF0C\u5DEE\u5F02 " + row.diff + " " + (stock.unit || "")), confirm);
      } catch (err) {
        if (current() && attempt === previewVersion) message.textContent = err.message;
      } finally {
        if (current()) preview.disabled = false;
      }
    };
  }
  async function refresh() {
    const seq = ++listRequest;
    draft++;
    list.replaceChildren();
    detail.replaceChildren();
    const query = new URLSearchParams({ page: String(page), per_page: "20" });
    if (warehouse.value) query.set("warehouse_id", warehouse.value);
    if (location.value) query.set("location_id", location.value);
    if (search.value.trim()) query.set("keyword", search.value.trim());
    try {
      const result = await request("/stock?" + query);
      if (!live() || seq !== listRequest) return;
      const table2 = element("table");
      const header = element("tr");
      for (const column of ["\u5546\u54C1", "\u4ED3\u5E93 / \u5E93\u4F4D", "\u6279\u6B21", "\u8D26\u9762", "\u53EF\u7528", "\u9884\u7559", "\u5355\u4F4D"]) header.append(element("th", column));
      if (result.can_count) header.append(element("th", "\u76D8\u70B9"));
      table2.append(header);
      for (const stock of result.data) {
        const row = element("tr");
        for (const value of [
          stock.product_name,
          [stock.warehouse_name, stock.location_code || stock.location_name || "\u672A\u5206\u914D\u5E93\u4F4D"].join(" / "),
          stock.batch_no || "\u2014",
          stock.quantity,
          stock.available_quantity,
          stock.reserved_quantity,
          stock.unit
        ]) row.append(element("td", value));
        if (result.can_count) {
          const action = element("td");
          action.append(button("\u76D8\u70B9", () => openCount(stock)));
          row.append(action);
        }
        table2.append(row);
      }
      const previous = button("\u4E0A\u4E00\u9875", () => {
        page--;
        refresh();
      });
      const next = button("\u4E0B\u4E00\u9875", () => {
        page++;
        refresh();
      });
      previous.disabled = page <= 1;
      next.disabled = page * 20 >= result.total;
      list.replaceChildren(
        result.data.length ? table2 : element("p", "\u6CA1\u6709\u7B26\u5408\u6761\u4EF6\u7684\u5E93\u5B58\u8BB0\u5F55\u3002"),
        previous,
        element("span", " \u7B2C " + page + " \u9875\uFF0C\u5171 " + result.total + " \u6761 "),
        next
      );
    } catch (err) {
      if (live() && seq === listRequest) message.textContent = err.message;
    }
  }
  function searchFirst() {
    message.textContent = "";
    page = 1;
    refresh();
  }
  warehouse.onchange = async () => {
    const seq = ++locationRequest;
    directory(location, [], "\u5168\u90E8\u5E93\u4F4D");
    location.disabled = true;
    searchFirst();
    if (!warehouse.value) return;
    try {
      const result = await request("/warehouses/" + warehouse.value + "/locations");
      if (live() && seq === locationRequest) {
        directory(location, result.data, "\u5168\u90E8\u5E93\u4F4D");
        location.disabled = false;
      }
    } catch (err) {
      if (live() && seq === locationRequest) message.textContent = err.message;
    }
  };
  location.onchange = searchFirst;
  filters.onsubmit = (ev) => {
    ev.preventDefault();
    searchFirst();
  };
  request("/warehouses").then((result) => {
    if (live()) directory(warehouse, result.data, "\u5168\u90E8\u4ED3\u5E93");
  }).catch((err) => {
    if (live()) message.textContent = err.message;
  });
  refresh();
  return dispose;
}

// xc/mods/xcagi-wms/frontend/src/index.js
var statuses = { assigned: "\u5F85\u62A5\u5DE5", reported: "\u5F85\u4EA4\u63A5", exception: "\u5F85\u5904\u7406\u5DEE\u5F02", closed: "\u5DF2\u7ED3\u5355", cancelled: "\u5DF2\u53D6\u6D88" };
var kinds = { putaway: "\u5165\u5E93\u4E0A\u67B6", pick: "\u51FA\u5E93\u62E3\u8D27" };
var actions = {
  dispatch: "\u6D3E\u5DE5",
  report: "\u767B\u8BB0\u5B9E\u4F5C\u6570\u91CF",
  close: "\u590D\u6838\u4EA4\u63A5",
  rework: "\u9000\u56DE\u91CD\u505A",
  accept_shortage: "\u63A5\u53D7\u5DEE\u5F02\u5E76\u4EA4\u63A5",
  cancel: "\u53D6\u6D88\u6D3E\u5DE5",
  reissue: "\u91CD\u65B0\u6D3E\u5DE5"
};
var pageSize = 20;
function el(tag, text) {
  const element2 = document.createElement(tag);
  if (text != null) element2.textContent = String(text);
  return element2;
}
function button2(text, onClick) {
  const element2 = el("button", text);
  element2.type = "button";
  element2.onclick = onClick;
  return element2;
}
function field(parent, label, control2) {
  const wrapper = el("label", label);
  control2.setAttribute("aria-label", label);
  wrapper.append(control2);
  parent.append(wrapper);
  return control2;
}
function input(parent, label, maxLength = 200) {
  const control2 = el("input");
  control2.maxLength = maxLength;
  control2.required = true;
  return field(parent, label, control2);
}
function select(parent, label, choices) {
  const control2 = el("select");
  for (const [value, text] of choices) control2.append(new Option(text, value));
  return field(parent, label, control2);
}
function table(headers, rows) {
  const element2 = el("table");
  const head = element2.createTHead().insertRow();
  for (const label of headers) {
    const cell = el("th", label);
    cell.scope = "col";
    head.append(cell);
  }
  const body = element2.createTBody();
  for (const cells of rows) {
    const tr = body.insertRow();
    for (const value of cells) tr.insertCell().append(value ?? "\u2014");
  }
  const scroll = el("div");
  scroll.className = "wms-scroll";
  scroll.append(element2);
  return scroll;
}
function description(source) {
  return [
    kinds[source.kind],
    source.product_name || "\u5546\u54C1 #" + source.product_id,
    source.warehouse_name || "\u4ED3\u5E93 #" + source.warehouse_id,
    source.location_name || source.location_code || source.location_id && "\u5E93\u4F4D #" + source.location_id,
    source.batch_no && "\u6279\u6B21 " + source.batch_no
  ].filter(Boolean).join(" \xB7 ");
}
function quantityTicks(value) {
  const match = /^(\d{1,14})(?:\.(\d{1,4}))?$/.exec(String(value).trim());
  return match ? BigInt(match[1]) * 10000n + BigInt((match[2] || "").padEnd(4, "0")) : null;
}
function pagination(result, openPage) {
  const nav = el("nav");
  nav.className = "wms-pager";
  nav.setAttribute("aria-label", "\u5206\u9875");
  const previous = button2("\u4E0A\u4E00\u9875", () => openPage(result.page - 1));
  const next = button2("\u4E0B\u4E00\u9875", () => openPage(result.page + 1));
  previous.disabled = result.page <= 1;
  next.disabled = result.page * result.per_page >= result.total;
  nav.append(previous, el("span", "\u7B2C " + result.page + " \u9875 \xB7 \u5171 " + result.total + " \u6761"), next);
  return nav;
}
function mount(root, sdk) {
  const style = el("link");
  style.rel = "stylesheet";
  style.href = new URL("./index.css", import.meta.url).href;
  document.head.append(style);
  const shell = el("section");
  shell.className = "xc-wms";
  const navigation = el("nav");
  navigation.className = "wms-tools";
  navigation.setAttribute("aria-label", "\u4ED3\u50A8\u5DE5\u4F5C\u533A");
  const content = el("div");
  let cleanup = () => {
  };
  let selected = null;
  function show(next) {
    if (sdk.signal.aborted || selected === next) return;
    cleanup();
    selected = next;
    for (const item of navigation.children) item.setAttribute("aria-pressed", String(item === next));
    content.replaceChildren();
    cleanup = next === tasks ? mountTasks(content, sdk) : mountCounts(content, sdk);
  }
  const tasks = button2("\u4ED3\u50A8\u4F5C\u4E1A", () => show(tasks));
  const counts = button2("\u5E93\u4F4D\u4E0E\u76D8\u70B9", () => show(counts));
  navigation.append(tasks, counts);
  shell.append(el("h1", "WMS \u4ED3\u50A8\u7BA1\u7406"), navigation, content);
  root.replaceChildren(shell);
  function unmount() {
    cleanup();
    style.remove();
    shell.remove();
    sdk.signal.removeEventListener("abort", unmount);
  }
  sdk.signal.addEventListener("abort", unmount, { once: true });
  if (sdk.signal.aborted) unmount();
  else show(tasks);
  return unmount;
}
function mountTasks(root, sdk) {
  const page = el("section");
  const title = el("h2", "\u4ED3\u50A8\u4F5C\u4E1A");
  const feedback = el("p");
  feedback.setAttribute("role", "status");
  const tools = el("div");
  tools.className = "wms-tools";
  const filter = select(tools, "\u4F5C\u4E1A\u72B6\u6001", [["", "\u5168\u90E8\u72B6\u6001"], ...Object.entries(statuses)]);
  const waveFilter = field(tools, "\u6CE2\u6B21", el("input"));
  waveFilter.placeholder = "\u5B8C\u6574\u6CE2\u6B21\u53F7";
  waveFilter.maxLength = 200;
  const apply = button2("\u67E5\u8BE2\u4F5C\u4E1A", () => run(() => loadList(1)));
  const add = button2("\u4ECE ERP \u6D41\u6C34\u6D3E\u5DE5", () => run(() => sources(1)));
  add.hidden = true;
  tools.append(apply, add);
  const list = el("section");
  list.setAttribute("aria-label", "\u4ED3\u50A8\u4F5C\u4E1A\u6E05\u5355");
  const detail = el("section");
  detail.setAttribute("aria-label", "\u4F5C\u4E1A\u8BE6\u60C5");
  page.append(title, tools, feedback, list, detail);
  root.replaceChildren(page);
  let active = true;
  let accessRevoked = false;
  let editable = false;
  let listVersion = 0;
  let detailVersion = 0;
  let currentPage = 1;
  const live = () => active && !accessRevoked && !sdk.signal.aborted;
  function dispose() {
    if (!active) return;
    active = false;
    page.remove();
    sdk.signal.removeEventListener("abort", dispose);
  }
  sdk.signal.addEventListener("abort", dispose, { once: true });
  async function request(path, body) {
    const response = await sdk.request(path, body ? {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    } : {});
    if (!live()) throw new Error("\u4F1A\u8BDD\u5DF2\u7ED3\u675F");
    if (response.status === 401 || response.status === 403) {
      accessRevoked = true;
      page.replaceChildren(el("p", "\u5F53\u524D\u8D26\u53F7\u65E0\u6CD5\u8BBF\u95EE\u4ED3\u50A8\u4F5C\u4E1A\uFF0C\u8BF7\u68C0\u67E5\u767B\u5F55\u4E0E\u6A21\u5757\u6743\u9650\u3002"));
      throw new Error("\u8BBF\u95EE\u53D7\u9650");
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const message = response.status < 500 && typeof payload.detail === "string" ? payload.detail : "\u8BF7\u6C42\u672A\u5B8C\u6210\uFF0C\u8BF7\u6838\u5BF9\u4ED3\u50A8\u4F5C\u4E1A\u8BB0\u5F55\u540E\u91CD\u8BD5\u3002";
      throw new Error(message);
    }
    return response.json();
  }
  function run(work) {
    if (!live()) return;
    feedback.textContent = "";
    work().catch((error) => {
      if (live()) feedback.textContent = error.message || "\u6682\u65F6\u65E0\u6CD5\u8BFB\u53D6\u4ED3\u50A8\u4F5C\u4E1A\u3002";
    });
  }
  function renderList(result) {
    const rows = result.data.map((row) => [
      button2("\u4F5C\u4E1A #" + row.id, () => run(() => open(row.id))),
      kinds[row.kind],
      row.source.product_name || "#" + row.source.product_id,
      row.wave,
      row.assignee,
      row.expected_quantity + " " + (row.source.unit || ""),
      statuses[row.status]
    ]);
    list.replaceChildren(rows.length ? table(["\u4F5C\u4E1A\u5355", "\u7C7B\u578B", "\u5546\u54C1", "\u6CE2\u6B21", "\u6267\u884C\u4EBA", "\u8BA1\u5212\u6570\u91CF", "\u72B6\u6001"], rows) : el("p", "\u5F53\u524D\u7B5B\u9009\u4E0B\u6CA1\u6709\u4ED3\u50A8\u4F5C\u4E1A\u3002"), pagination(result, (number) => run(() => loadList(number))));
  }
  async function loadList(number) {
    const version = ++listVersion;
    const params = new URLSearchParams({ page: String(number), per_page: String(pageSize) });
    if (filter.value) params.set("status", filter.value);
    if (waveFilter.value.trim()) params.set("wave", waveFilter.value.trim());
    list.replaceChildren(el("p", "\u6B63\u5728\u8BFB\u53D6\u4ED3\u50A8\u4F5C\u4E1A\u2026"));
    let result;
    try {
      result = await request("/tasks?" + params);
    } catch (error) {
      if (!live() || version !== listVersion) return;
      list.replaceChildren(button2("\u91CD\u65B0\u8BFB\u53D6\u6E05\u5355", () => run(() => loadList(number))));
      throw error;
    }
    if (!live() || version !== listVersion) return;
    const lastPage = Math.max(1, Math.ceil(result.total / pageSize));
    if (number > lastPage) return loadList(lastPage);
    if (editable && !result.can_edit) {
      ++detailVersion;
      detail.replaceChildren();
    }
    editable = result.can_edit === true;
    currentPage = result.page;
    add.hidden = !editable;
    renderList(result);
  }
  function beginView(title2) {
    const version = ++detailVersion;
    detail.replaceChildren(el("h2", title2), el("p", "\u6B63\u5728\u8BFB\u53D6\u2026"));
    return version;
  }
  async function readDetail(path, version, retry) {
    try {
      const row = await request(path);
      return live() && version === detailVersion ? row : null;
    } catch (error) {
      if (!live() || version !== detailVersion) return null;
      detail.replaceChildren(button2("\u91CD\u65B0\u8BFB\u53D6", () => run(retry)));
      throw error;
    }
  }
  async function sources(number) {
    if (!editable) return;
    const version = beginView("\u9009\u62E9 ERP \u5DF2\u8FC7\u8D26\u6D41\u6C34");
    const params = new URLSearchParams({ page: String(number), per_page: String(pageSize) });
    const result = await readDetail("/sources?" + params, version, () => sources(number));
    if (!result) return;
    const rows = result.data.map((source) => [
      source.task_id ? button2("\u6D41\u6C34 #" + source.id + " \xB7 \u6253\u5F00\u4F5C\u4E1A #" + source.task_id, () => run(() => open(source.task_id))) : button2("\u9009\u62E9\u6D41\u6C34 #" + source.id, () => dispatch(source)),
      description(source),
      source.quantity + " " + (source.unit || "")
    ]);
    detail.replaceChildren(
      el("h2", "\u9009\u62E9 ERP \u5DF2\u8FC7\u8D26\u6D41\u6C34"),
      rows.length ? table(["ERP \u6D41\u6C34", "\u4F5C\u4E1A\u6765\u6E90", "\u6570\u91CF"], rows) : el("p", "\u6B64\u9875\u6CA1\u6709\u53EF\u9009\u62E9\u7684\u5165\u5E93\u6216\u51FA\u5E93\u6D41\u6C34\u3002"),
      pagination(result, (page2) => run(() => sources(page2)))
    );
  }
  function submission(form, label, work) {
    const save = el("button", label);
    save.type = "submit";
    form.append(save);
    form.onsubmit = (event) => {
      event.preventDefault();
      if (!live() || !editable || save.disabled || !form.reportValidity()) return;
      run(async () => {
        save.disabled = true;
        try {
          await work();
        } finally {
          save.disabled = false;
        }
      });
    };
  }
  function dispatch(source) {
    if (!live() || !editable) return;
    const version = ++detailVersion;
    const form = el("form");
    const wave = input(form, "\u6D3E\u5DE5\u6CE2\u6B21");
    const assignee = input(form, "\u6267\u884C\u4EBA");
    const requestId = crypto.randomUUID();
    submission(form, "\u786E\u8BA4\u6D3E\u5DE5", async () => {
      const row = await request("/tasks", { request_id: requestId, source_id: source.id, wave: wave.value.trim(), assignee: assignee.value.trim() });
      if (!live()) return;
      if (version === detailVersion) receipt(row);
      await loadList(1);
    });
    detail.replaceChildren(
      el("h2", "\u6D3E\u5DE5 \xB7 ERP \u6D41\u6C34 #" + source.id),
      el("p", description(source) + " \xB7 " + source.quantity + " " + (source.unit || "")),
      el("p", "\u8BE5\u6D41\u6C34\u5DF2\u5B8C\u6210\u5E93\u5B58\u8FC7\u8D26\u3002\u6B64\u5904\u8BB0\u5F55\u5B9E\u9645\u4F5C\u4E1A\u4E0E\u4EA4\u63A5\u3002"),
      form,
      button2("\u91CD\u9009\u6D41\u6C34", () => run(() => sources(1)))
    );
  }
  async function open(id) {
    const version = beginView("\u4F5C\u4E1A #" + id);
    const row = await readDetail("/tasks/" + id, version, () => open(id));
    if (row) receipt(row);
  }
  function receipt(row) {
    const version = ++detailVersion;
    const timeline = el("ol");
    for (const event of row.history) {
      const data = event.params;
      const when = new Date(event.at).toLocaleString();
      timeline.append(el("li", [
        when,
        event.actor_name,
        actions[event.action] || event.action,
        data.wave && "\u6CE2\u6B21 " + data.wave,
        data.assignee && "\u6267\u884C\u4EBA " + data.assignee,
        data.completed_quantity != null && "\u5B9E\u4F5C " + data.completed_quantity,
        data.reason,
        data.handover_ref && "\u51ED\u8BC1 " + data.handover_ref
      ].filter(Boolean).join(" \xB7 ")));
    }
    const unit = row.source.unit || "";
    const quantities = ["\u8BA1\u5212 " + row.expected_quantity + unit];
    if (row.completed_quantity != null) quantities.push("\u5B9E\u4F5C " + row.completed_quantity + unit, "\u77ED\u5C11 " + row.shortage_quantity + unit);
    const reference = row.source.reference_id ? " \xB7 ERP \u539F\u5355 " + (row.source.reference_type || "") + " #" + row.source.reference_id : "";
    detail.replaceChildren(
      el("h2", "\u4F5C\u4E1A #" + row.id + " \xB7 " + statuses[row.status]),
      el("p", "ERP \u6D41\u6C34 #" + row.movement_id + " \xB7 " + description(row.source) + reference),
      el("p", "\u6CE2\u6B21 " + row.wave + " \xB7 \u6267\u884C\u4EBA " + row.assignee + " \xB7 " + quantities.join(" / ")),
      el("h3", "\u4F5C\u4E1A\u8BB0\u5F55"),
      timeline,
      button2("\u5237\u65B0\u8BE6\u60C5", () => run(() => open(row.id)))
    );
    if (!editable) return;
    const available = {
      assigned: ["report", ...row.can_cancel ? ["cancel"] : []],
      reported: ["close"],
      exception: ["rework", "accept_shortage"],
      cancelled: ["reissue"],
      closed: []
    }[row.status];
    if (!available?.length) return;
    const form = el("form");
    const action = select(form, "\u529E\u7406\u64CD\u4F5C", available.map((code) => [code, actions[code]]));
    const fields = el("div");
    form.append(fields);
    function editor() {
      fields.replaceChildren();
      const code = action.value;
      const args = {};
      if (code === "reissue") {
        args.wave = input(fields, "\u6D3E\u5DE5\u6CE2\u6B21");
        args.assignee = input(fields, "\u6267\u884C\u4EBA");
      }
      if (code === "report") {
        let validate = function() {
          const actual = quantityTicks(amount.value);
          amount.setCustomValidity(amount.value && (actual == null || expected == null || actual > expected) ? "\u8BF7\u8F93\u5165\u4E0D\u8D85\u8FC7\u8BA1\u5212\u6570\u91CF\u7684\u975E\u8D1F\u6570\uFF0C\u6700\u591A\u56DB\u4F4D\u5C0F\u6570\u3002" : "");
          reason.required = actual != null && expected != null && actual < expected;
          reason.parentElement.hidden = !reason.required;
        };
        const amount = input(fields, "\u5B9E\u4F5C\u6570\u91CF", 19);
        amount.inputMode = "decimal";
        amount.placeholder = "\u6700\u591A\u56DB\u4F4D\u5C0F\u6570";
        args.completed_quantity = amount;
        const reason = input(fields, "\u77ED\u5C11\u539F\u56E0", 1e3);
        args.reason = reason;
        const expected = quantityTicks(row.expected_quantity);
        amount.oninput = validate;
        validate();
      } else if (code !== "close") {
        args.reason = input(fields, "\u5904\u7406\u539F\u56E0", 1e3);
      }
      if (code === "close" || code === "accept_shortage") args.handover_ref = input(fields, "\u4EA4\u63A5\u51ED\u8BC1\u53F7");
      return args;
    }
    let inputs = editor();
    action.onchange = () => {
      inputs = editor();
    };
    submission(form, "\u63D0\u4EA4\u4F5C\u4E1A\u8BB0\u5F55", async () => {
      const body = { expected_version: row.version, action: action.value };
      for (const [key, control2] of Object.entries(inputs)) {
        if (control2.required) body[key] = control2.value.trim();
      }
      const updated = await request("/tasks/" + row.id + "/actions", body);
      if (!live()) return;
      if (version === detailVersion) receipt(updated);
      await loadList(currentPage);
    });
    detail.append(form);
  }
  filter.onchange = () => run(() => loadList(1));
  if (sdk.signal.aborted) dispose();
  else run(() => loadList(1));
  return dispose;
}
export {
  mount
};
