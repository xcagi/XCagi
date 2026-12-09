// xc/mods/xcagi-mes/frontend/src/index.js
var states = { draft: "\u8349\u7A3F", confirmed: "\u5DF2\u4E0B\u8FBE", in_progress: "\u751F\u4EA7\u4E2D", done: "\u5DF2\u5B8C\u5DE5", cancelled: "\u5DF2\u53D6\u6D88" };
var steps = {
  draft: ["confirm", "confirm_order", "\u4E0B\u8FBE\u5DE5\u5355"],
  confirmed: ["consume", "consume", "\u786E\u8BA4\u9886\u6599\u51FA\u5E93"],
  in_progress: ["finish", "finish", "\u786E\u8BA4\u5B8C\u5DE5\u5165\u5E93"]
};
function el(tag, value) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  return node;
}
function field(caption, input) {
  const label = el("label", caption + " ");
  label.append(input);
  return label;
}
function choice(value, text) {
  return Object.assign(el("option", text), { value: String(value) });
}
function table(headings, rows) {
  const result = el("table");
  const head = result.createTHead().insertRow();
  for (const name of headings) head.append(el("th", name));
  const body = result.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) tr.insertCell().append(value ?? "\u2014");
  }
  return result;
}
function product(line) {
  return line.product_name || "\u4EA7\u54C1 #" + line.product_id;
}
function newRequestNumber(prefix) {
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  return prefix + Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}
function mount(root, sdk) {
  let active = true;
  let permissions = /* @__PURE__ */ new Set();
  let page = 1;
  const controls = el("fieldset");
  controls.className = "mes-controls";
  const style = el("style", `
    .mes-controls { border: 0; padding: 0; margin: 0; min-width: 0; }
    .mes-controls section { margin: 1.25rem 0; overflow-x: auto; }
    .mes-controls input, .mes-controls select, .mes-controls button { margin: .25rem .5rem .25rem 0; padding: .35rem .5rem; }
    .mes-controls label { display: inline-block; margin-right: .5rem; }
    .mes-controls table { border-collapse: collapse; width: 100%; }
    .mes-controls th, .mes-controls td { text-align: start; padding: .45rem; border-bottom: 1px solid #8886; }
  `);
  const status = el("p");
  status.setAttribute("role", "status");
  const filter = el("select");
  filter.append(choice("", "\u5168\u90E8\u72B6\u6001"), ...Object.entries(states).map(([value, label]) => choice(value, label)));
  const editor = el("section");
  const list = el("section");
  const detail = el("section");
  const createTools = el("span");
  const alive = () => active && !sdk.signal.aborted;
  async function request(path, method = "GET", data) {
    const init = { method };
    if (data !== void 0) Object.assign(init, { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
    const response = await sdk.request(path, init);
    const body = await response.json();
    if (!alive()) throw new Error("\u4F1A\u8BDD\u5DF2\u7ED3\u675F");
    if (!response.ok || body.success !== true) {
      const message = body.detail?.message || body.detail || body.message;
      throw new Error(response.status < 500 && typeof message === "string" ? message : "\u8BF7\u6C42\u5931\u8D25\uFF0C\u8BF7\u5237\u65B0\u5DE5\u5355\u6838\u5BF9\u7ED3\u679C\u3002");
    }
    return body;
  }
  async function run(fn) {
    if (!alive() || controls.disabled) return;
    controls.disabled = true;
    status.textContent = "\u6B63\u5728\u8BFB\u53D6\u6216\u63D0\u4EA4\u2026";
    try {
      const message = await fn();
      if (alive()) status.textContent = typeof message === "string" ? message : "";
    } catch (error) {
      if (alive()) status.textContent = error.message;
    } finally {
      if (alive()) controls.disabled = false;
    }
  }
  function button(text, fn, validate) {
    const control = el("button", text);
    control.type = "button";
    control.onclick = () => {
      if (!validate || validate()) run(fn);
    };
    return control;
  }
  async function warehouses(preferred) {
    const { data } = await request("/warehouses");
    const select = el("select");
    select.required = true;
    select.append(choice("", "\u8BF7\u9009\u62E9\u4ED3\u5E93"), ...data.map((row) => choice(row.id, row.name || "\u4ED3\u5E93 #" + row.id)));
    if (data.some((row) => row.id === preferred)) select.value = String(preferred);
    return select;
  }
  async function showReports(order, section, offset = 1) {
    const path = "/orders/" + order.id + "/reports";
    const records = await request(path + "?page=" + offset + "&per_page=30");
    section.replaceChildren(el("h3", "\u5DE5\u5E8F\u62A5\u5DE5"));
    if (records.data.length) {
      section.append(table(
        ["\u5DE5\u5E8F", "\u5DE5\u4F5C\u4E2D\u5FC3", "\u73ED\u6B21", "\u5408\u683C\u6570\u91CF", "\u62A5\u5DE5\u4EBA", "\u62A5\u5DE5\u65F6\u95F4"],
        records.data.map((row) => [row.operation, row.work_center, row.shift, row.good_quantity, row.operator, row.reported_at])
      ));
    } else section.append(el("p", "\u5C1A\u65E0\u5DE5\u5E8F\u62A5\u5DE5\u8BB0\u5F55"));
    if (offset > 1) section.append(button("\u4E0A\u4E00\u9875\u62A5\u5DE5", () => showReports(order, section, offset - 1)));
    if (offset * records.per_page < records.total) section.append(button("\u4E0B\u4E00\u9875\u62A5\u5DE5", () => showReports(order, section, offset + 1)));
    if (order.status !== "in_progress" || !permissions.has("report")) return;
    const form = el("form");
    const operation = Object.assign(el("input"), { required: true, maxLength: 64, pattern: ".*\\S.*" });
    const workCenter = Object.assign(el("input"), { required: true, maxLength: 64, pattern: ".*\\S.*" });
    const shift = Object.assign(el("input"), { required: true, maxLength: 64, pattern: ".*\\S.*" });
    const good = Object.assign(el("input"), { type: "number", min: "1", max: String(order.quantity), step: "1", required: true });
    const requestId = newRequestNumber("RPT-");
    form.append(
      field("\u5DE5\u5E8F\u540D\u79F0", operation),
      field("\u5DE5\u4F5C\u4E2D\u5FC3", workCenter),
      field("\u73ED\u6B21", shift),
      field("\u672C\u6B21\u5408\u683C\u6570\u91CF", good),
      el("button", "\u63D0\u4EA4\u62A5\u5DE5")
    );
    form.onsubmit = (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      run(async () => {
        await request(path, "POST", {
          operation: operation.value.trim(),
          work_center: workCenter.value.trim(),
          shift: shift.value.trim(),
          good_quantity: Number(good.value),
          request_id: requestId
        });
        section.replaceChildren(button("\u5237\u65B0\u62A5\u5DE5\u8BB0\u5F55", () => showReports(order, section)));
        await showReports(order, section);
        return "\u5DE5\u5E8F\u62A5\u5DE5\u5DF2\u767B\u8BB0";
      });
    };
    section.append(el("p", "\u5206\u73ED\u6B21\u7D2F\u8BA1\u540C\u4E00\u5DE5\u5E8F\u7684\u5408\u683C\u6570\u91CF\u3002\u5DF2\u62A5\u5DE5\u7684\u6BCF\u9053\u5DE5\u5E8F\u5747\u8FBE\u5230\u8BA1\u5212\u4EA7\u91CF\u540E\uFF0C\u53EF\u786E\u8BA4\u5B8C\u5DE5\u5165\u5E93\u3002"), form);
  }
  async function showDetail(id) {
    detail.replaceChildren();
    const { data: order } = await request("/orders/" + id);
    detail.append(
      el("h2", "\u5DE5\u5355 " + order.order_no),
      el("p", product(order) + "\u3000\u8BA1\u5212\u4EA7\u91CF " + order.quantity + "\u3000" + (states[order.status] || order.status)),
      el("h3", "\u5DE5\u5355\u7528\u6599"),
      table(["\u539F\u6599", "\u9700\u6C42\u91CF", "\u5DF2\u9886\u91CF", "\u5355\u4F4D"], order.lines.map((row) => [product(row), row.quantity, row.consumed_quantity, row.unit])),
      el("h3", "\u5E93\u5B58\u6D41\u6C34")
    );
    detail.append(order.movements.length ? table(
      ["\u6D41\u6C34\u53F7", "\u51FA\u5165\u5E93", "\u4EA7\u54C1\u7F16\u53F7", "\u4ED3\u5E93\u7F16\u53F7", "\u6279\u6B21", "\u6570\u91CF", "\u7ECF\u529E\u4EBA", "\u65F6\u95F4"],
      order.movements.map((row) => [
        row.transaction_id,
        { in: "\u5165\u5E93", out: "\u51FA\u5E93" }[row.transaction_type] || row.transaction_type,
        row.product_id,
        row.warehouse_id,
        row.batch_no,
        row.quantity,
        row.operator,
        row.transaction_date
      ])
    ) : el("p", "\u6682\u65E0\u5E93\u5B58\u6D41\u6C34"));
    const reports = el("section");
    detail.append(reports);
    try {
      await showReports(order, reports);
    } catch (error) {
      if (!alive()) return;
      reports.replaceChildren(el("p", "\u62A5\u5DE5\u8BB0\u5F55\u8BFB\u53D6\u5931\u8D25"), button("\u5237\u65B0\u62A5\u5DE5\u8BB0\u5F55", () => showReports(order, reports)));
    }
    const next = steps[order.status];
    if (!next || !permissions.has(next[1])) return;
    const [action, , label] = next;
    let warehouse;
    if (action !== "confirm") {
      warehouse = await warehouses(order.warehouse_id);
      detail.append(field(action === "consume" ? "\u9886\u6599\u4ED3\u5E93" : "\u6210\u54C1\u5165\u5E93\u4ED3\u5E93", warehouse));
    }
    detail.append(button(label, async () => {
      detail.replaceChildren(button("\u91CD\u65B0\u8BFB\u53D6\u5DE5\u5355", () => showDetail(id)));
      await request("/orders/" + id + "/" + action, "POST", warehouse ? { warehouse_id: Number(warehouse.value) } : void 0);
      await loadList();
      await showDetail(id);
      return label + "\u5DF2\u5B8C\u6210";
    }, () => !warehouse || warehouse.reportValidity()));
  }
  async function openEditor() {
    editor.replaceChildren();
    const form = el("form");
    const orderNo = Object.assign(el("input"), { value: newRequestNumber("MO-"), required: true, maxLength: 50, pattern: ".*\\S.*" });
    const quantity = Object.assign(el("input"), { type: "number", min: "1", max: "2147483647", step: "1", required: true, value: "1" });
    const warehouse = await warehouses();
    const bom = el("select");
    bom.required = true;
    const pager = el("span");
    const preview = el("div");
    async function loadBoms(offset) {
      const result = await request("/boms?page=" + offset + "&per_page=30");
      bom.replaceChildren(choice("", "\u8BF7\u9009\u62E9\u7269\u6599\u6E05\u5355"), ...result.data.map((row) => choice(row.id, row.code + " \xB7 " + product(row))));
      pager.replaceChildren();
      if (offset > 1) pager.append(button("\u4E0A\u4E00\u9875\u7269\u6599\u6E05\u5355", () => loadBoms(offset - 1)));
      if (offset * result.per_page < result.total) pager.append(button("\u4E0B\u4E00\u9875\u7269\u6599\u6E05\u5355", () => loadBoms(offset + 1)));
      preview.replaceChildren();
    }
    await loadBoms(1);
    const payload = () => ({ bom_id: Number(bom.value), quantity: Number(quantity.value), warehouse_id: Number(warehouse.value) });
    form.append(field("\u7269\u6599\u6E05\u5355", bom), pager, field("\u8BA1\u5212\u4EA7\u91CF", quantity), field("\u8BA1\u5212\u4ED3\u5E93", warehouse));
    form.addEventListener("input", () => preview.replaceChildren());
    if (permissions.has("preview_material_requirements")) form.append(button("\u9884\u4F30\u7528\u6599", async () => {
      const { data } = await request("/preview", "POST", payload());
      preview.replaceChildren(
        el("p", data.all_materials_sufficient ? "\u5F53\u524D\u53EF\u7528\u5E93\u5B58\u5145\u8DB3" : "\u5F53\u524D\u5B58\u5728\u7F3A\u6599"),
        table(
          ["\u539F\u6599", "\u9700\u6C42\u91CF", "\u5F53\u524D\u53EF\u7528", "\u7F3A\u53E3", "\u5355\u4F4D"],
          data.materials.map((row) => [product(row), row.required_quantity, row.available_quantity, row.shortage_quantity, row.unit])
        )
      );
    }, () => form.reportValidity()));
    if (permissions.has("create_order")) {
      form.append(field("\u5DE5\u5355\u53F7", orderNo), el("button", "\u521B\u5EFA\u8349\u7A3F"));
    }
    form.onsubmit = (event) => {
      event.preventDefault();
      if (!permissions.has("create_order") || !form.reportValidity()) return;
      run(async () => {
        const { data } = await request("/orders", "POST", { ...payload(), order_no: orderNo.value.trim() });
        editor.replaceChildren();
        filter.value = "";
        page = 1;
        await loadList();
        await showDetail(data.id);
        return "\u5DF2\u521B\u5EFA\u5DE5\u5355 " + data.order_no;
      });
    };
    editor.append(
      el("h2", permissions.has("create_order") ? "\u65B0\u5EFA\u751F\u4EA7\u5DE5\u5355" : "\u7528\u6599\u9884\u4F30"),
      form,
      preview,
      button("\u5173\u95ED\u8868\u5355", () => editor.replaceChildren())
    );
  }
  async function loadList() {
    list.replaceChildren();
    createTools.replaceChildren();
    const params = new URLSearchParams({ page: String(page), per_page: "30" });
    if (filter.value) params.set("status", filter.value);
    const result = await request("/orders?" + params);
    permissions = new Set(result.permissions);
    if (permissions.has("query_boms") && (permissions.has("create_order") || permissions.has("preview_material_requirements"))) {
      createTools.append(button(permissions.has("create_order") ? "\u65B0\u5EFA\u5DE5\u5355" : "\u7528\u6599\u9884\u4F30", openEditor));
    }
    list.append(el("h2", "\u751F\u4EA7\u5DE5\u5355\uFF08" + result.total + "\uFF09"));
    if (result.data.length) {
      list.append(table(["\u5DE5\u5355\u53F7", "\u6210\u54C1", "\u8BA1\u5212\u4EA7\u91CF", "\u72B6\u6001"], result.data.map((row) => [
        button(row.order_no, () => showDetail(row.id)),
        product(row),
        row.quantity,
        states[row.status] || row.status
      ])));
    } else list.append(el("p", "\u5F53\u524D\u7B5B\u9009\u6761\u4EF6\u4E0B\u6CA1\u6709\u5DE5\u5355"));
    if (page > 1) list.append(button("\u4E0A\u4E00\u9875\u5DE5\u5355", () => {
      page--;
      return refresh();
    }));
    if (page * result.per_page < result.total) list.append(button("\u4E0B\u4E00\u9875\u5DE5\u5355", () => {
      page++;
      return refresh();
    }));
  }
  function refresh() {
    editor.replaceChildren();
    detail.replaceChildren();
    return loadList();
  }
  filter.onchange = () => {
    page = 1;
    run(refresh);
  };
  controls.append(field("\u5DE5\u5355\u72B6\u6001", filter), button("\u5237\u65B0\u5DE5\u5355", refresh), createTools, editor, list, detail);
  root.replaceChildren(style, el("h1", "MES \u751F\u4EA7\u6267\u884C\u7BA1\u7406"), controls, status);
  run(refresh);
  return () => {
    active = false;
    root.replaceChildren();
  };
}
export {
  mount
};
