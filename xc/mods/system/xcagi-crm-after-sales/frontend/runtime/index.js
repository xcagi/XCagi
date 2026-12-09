// xc/mods/xcagi-crm-after-sales/frontend/src/index.js
var states = { open: "\u5F85\u53D7\u7406", processing: "\u5904\u7406\u4E2D", resolved: "\u5F85\u56DE\u8BBF", closed: "\u5DF2\u7ED3\u5355" };
var ratings = { satisfied: "\u6EE1\u610F", neutral: "\u4E00\u822C", dissatisfied: "\u4E0D\u6EE1\u610F" };
var actions = {
  open: [["processing", "\u53D7\u7406\u5DE5\u5355"]],
  processing: [["resolved", "\u767B\u8BB0\u89E3\u51B3\u7ED3\u679C"]],
  resolved: [["closed", "\u56DE\u8BBF\u7ED3\u5355"], ["processing", "\u9000\u56DE\u5904\u7406"]],
  closed: []
};
function node(tag, value) {
  const item = document.createElement(tag);
  if (value != null) item.textContent = String(value);
  return item;
}
function options(pairs, blank) {
  const select = node("select");
  if (blank != null) select.append(new Option(blank, ""));
  for (const [value, text] of pairs) select.append(new Option(text, value));
  return select;
}
function field(form, label, input, maxLength) {
  const group = node("label", label + " ");
  if (maxLength) input.maxLength = maxLength;
  group.append(input);
  form.append(group, node("br"));
  return input;
}
async function mount(root, sdk) {
  let active = true;
  let page = 1;
  let listSequence = 0;
  let viewSequence = 0;
  let canEdit = false;
  const title = node("h1", "\u552E\u540E\u5DE5\u5355");
  const toolbar = node("div");
  const filter = options(Object.entries(states), "\u5168\u90E8\u72B6\u6001");
  filter.setAttribute("aria-label", "\u7B5B\u9009\u5DE5\u5355\u72B6\u6001");
  const add = node("button", "\u767B\u8BB0\u5DE5\u5355");
  const list = node("div");
  const detail = node("section");
  const feedback = node("p");
  feedback.setAttribute("role", "status");
  toolbar.append(filter, add);
  root.replaceChildren(title, toolbar, feedback, list, detail);
  async function request(path, body) {
    const response = await sdk.request(path, body ? {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    } : {});
    const payload = await response.json();
    if (!response.ok) throw Error(typeof payload.detail === "string" ? payload.detail : "\u8BF7\u6C42\u672A\u5B8C\u6210\uFF0C\u8BF7\u6838\u5BF9\u8F93\u5165\u5E76\u91CD\u8BD5\u3002");
    return payload;
  }
  function run(work) {
    feedback.textContent = "";
    work().catch((error) => {
      if (active && !sdk.signal.aborted) feedback.textContent = error.message;
    });
  }
  async function refresh() {
    const sequence = ++listSequence;
    const rows = await request("/tickets?" + new URLSearchParams({
      page: String(page),
      per_page: "20",
      ...filter.value ? { status: filter.value } : {}
    }));
    if (!active || sequence !== listSequence) return;
    canEdit = rows.can_edit;
    add.hidden = !canEdit;
    const table = node("table");
    const head = node("tr");
    for (const label of ["\u5DE5\u5355", "\u5BA2\u6237", "\u4F18\u5148\u7EA7", "\u72B6\u6001"]) head.append(node("th", label));
    table.append(head);
    for (const row of rows.data) {
      const tr = node("tr");
      const subject = node("button", "#" + row.id + " " + row.subject);
      subject.onclick = () => run(() => open(row.id));
      const cell = node("td");
      cell.append(subject);
      tr.append(cell, node("td", row.customer_name), node("td", row.priority === "urgent" ? "\u7D27\u6025" : "\u666E\u901A"), node("td", states[row.status]));
      table.append(tr);
    }
    const pages = node("div");
    const prev = node("button", "\u4E0A\u4E00\u9875");
    const next = node("button", "\u4E0B\u4E00\u9875");
    prev.disabled = page <= 1;
    next.disabled = page * 20 >= rows.total;
    prev.onclick = () => {
      page--;
      run(refresh);
    };
    next.onclick = () => {
      page++;
      run(refresh);
    };
    pages.append(prev, node("span", " \u7B2C " + page + " \u9875\uFF0C\u5171 " + rows.total + " \u9879 "), next);
    list.replaceChildren(rows.data.length ? table : node("p", "\u5F53\u524D\u7B5B\u9009\u4E0B\u6CA1\u6709\u5DE5\u5355\u3002"), pages);
  }
  function renderTicket(row) {
    viewSequence++;
    detail.replaceChildren(
      node("h2", "#" + row.id + " " + row.subject),
      node("p", row.customer_name + " \xB7 " + states[row.status]),
      node("h3", "\u5904\u7406\u8BB0\u5F55")
    );
    const timeline = node("ol");
    for (const event of row.history) {
      timeline.append(node("li", [states[event.status], event.note, ratings[event.satisfaction], event.actor_name, new Date(event.at).toLocaleString()].filter(Boolean).join(" \xB7 ")));
    }
    detail.append(timeline);
    if (!canEdit || !actions[row.status]?.length) return;
    const form = node("form");
    const status = field(form, "\u4E0B\u4E00\u6B65", options(actions[row.status]));
    const note = field(form, "\u5904\u7406\u6216\u56DE\u8BBF\u8BB0\u5F55", node("textarea"), 4e3);
    const satisfaction = row.status === "resolved" ? field(form, "\u5BA2\u6237\u56DE\u8BBF\u8BC4\u4EF7", options(Object.entries(ratings), "\u672A\u53D6\u5F97\u8BC4\u4EF7")) : null;
    note.required = true;
    const save = node("button", "\u4FDD\u5B58\u5904\u7406\u8BB0\u5F55");
    form.append(save);
    form.onsubmit = (event) => {
      event.preventDefault();
      run(async () => {
        const sequence = viewSequence;
        save.disabled = true;
        try {
          const updated = await request("/tickets/" + row.id + "/actions", { expected_version: row.version, status: status.value, note: note.value, satisfaction: satisfaction?.value || null });
          if (active && sequence === viewSequence) renderTicket(updated);
          await refresh();
        } finally {
          save.disabled = false;
        }
      });
    };
    detail.append(form);
  }
  async function open(id) {
    const sequence = ++viewSequence;
    const row = await request("/tickets/" + id);
    if (active && sequence === viewSequence) renderTicket(row);
  }
  function newTicket() {
    const sequence = ++viewSequence;
    const form = node("form");
    const search = field(form, "\u641C\u7D22\u5BA2\u6237", node("input"), 200);
    const searchButton = node("button", "\u67E5\u627E\u5BA2\u6237");
    searchButton.type = "button";
    form.append(searchButton);
    const customer = field(form, "\u9009\u62E9\u5BA2\u6237", options([], "\u8BF7\u9009\u62E9\u5BA2\u6237"));
    customer.required = true;
    let searchSequence = 0;
    async function lookup() {
      const current = ++searchSequence;
      const response = await request("/customers?" + new URLSearchParams({ q: search.value }));
      if (!active || sequence !== viewSequence || current !== searchSequence) return;
      customer.replaceChildren(new Option(response.data.length ? "\u8BF7\u9009\u62E9\u5BA2\u6237" : "\u6CA1\u6709\u5339\u914D\u7684\u5BA2\u6237", ""));
      for (const row of response.data) customer.append(new Option(row.customer_name + " (#" + row.id + ")", row.id));
    }
    searchButton.onclick = () => run(lookup);
    const subject = field(form, "\u95EE\u9898\u6807\u9898", node("input"), 200);
    const description = field(form, "\u95EE\u9898\u63CF\u8FF0", node("textarea"), 4e3);
    const priority = field(form, "\u4F18\u5148\u7EA7", options([["normal", "\u666E\u901A"], ["urgent", "\u7D27\u6025"]]));
    subject.required = description.required = true;
    const save = node("button", "\u63D0\u4EA4\u5DE5\u5355");
    form.append(save);
    const id = crypto.randomUUID();
    form.onsubmit = (event) => {
      event.preventDefault();
      run(async () => {
        save.disabled = true;
        try {
          const row = await request("/tickets", {
            request_id: id,
            customer_id: Number(customer.value),
            subject: subject.value,
            description: description.value,
            priority: priority.value
          });
          if (active && sequence === viewSequence) renderTicket(row);
          await refresh();
        } finally {
          save.disabled = false;
        }
      });
    };
    detail.replaceChildren(node("h2", "\u767B\u8BB0\u5DE5\u5355"), form);
    run(lookup);
  }
  add.hidden = true;
  add.onclick = newTicket;
  filter.onchange = () => {
    page = 1;
    run(refresh);
  };
  run(refresh);
  return () => {
    active = false;
    root.replaceChildren();
  };
}
export {
  mount
};
