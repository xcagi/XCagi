// xc/mods/xcagi-crm-sales-planning/frontend/src/index.js
function el(tag, text) {
  const result = document.createElement(tag);
  if (text != null) result.textContent = text;
  return result;
}
function field(form, label, input) {
  const wrapper = el("label", label + " ");
  wrapper.append(input);
  form.append(wrapper);
}
async function mount(root, sdk) {
  let active = true;
  let cycle = 0;
  let page = 1;
  const period = el("input");
  period.type = "month";
  period.setAttribute("aria-label", "\u8BA1\u5212\u6708\u4EFD");
  const today = /* @__PURE__ */ new Date();
  period.value = today.getFullYear() + "-" + String(today.getMonth() + 1).padStart(2, "0");
  const body = el("section");
  const detail = el("section");
  const status = el("p");
  status.setAttribute("role", "status");
  root.replaceChildren(el("h1", "\u9500\u552E\u76EE\u6807\u4E0E\u9884\u6D4B"), period, status, body, detail);
  async function request(path, payload) {
    const response = await sdk.request(path, payload ? {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    } : {});
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "\u64CD\u4F5C\u5931\u8D25\uFF0C\u8BF7\u6838\u5BF9\u6743\u9650\u548C\u8F93\u5165\u3002");
    return data;
  }
  function run(fn) {
    status.textContent = "";
    Promise.resolve().then(fn).catch((error) => {
      if (active && !sdk.signal.aborted) status.textContent = error.message;
    });
  }
  function button(label, fn) {
    const control = el("button", label);
    control.type = "button";
    control.onclick = () => run(fn);
    return control;
  }
  function editor(name, path, current, displayCycle) {
    const form = el("form");
    const amount = el("input");
    Object.assign(amount, { type: "number", step: "0.01", min: "0", required: true, value: current?.amount || "" });
    const note = el("textarea");
    Object.assign(note, { required: true, maxLength: 1e3 });
    field(form, "\u91D1\u989D\uFF08\u4EBA\u6C11\u5E01\u5143\uFF09", amount);
    field(form, "\u5224\u65AD\u4F9D\u636E\u6216\u8C03\u6574\u8BF4\u660E", note);
    const save = el("button", "\u4FDD\u5B58");
    form.append(save);
    form.onsubmit = (event) => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      run(async () => {
        try {
          await request(path, { base_version: current?.version || 0, amount: amount.value, note: note.value });
          if (displayCycle === cycle) await refresh();
        } finally {
          save.disabled = false;
        }
      });
    };
    detail.replaceChildren(el("h2", name), form);
  }
  function history(base, row, offset = 1) {
    const before = cycle;
    return request(base + "/history/" + row.opportunity_id + "?page=" + offset).then((result) => {
      if (before !== cycle || !active) return;
      const list = el("ol");
      for (const item of result.records) {
        list.append(el("li", "V" + item.version + " \xB7 \xA5" + item.amount + " \xB7 " + item.note + " \xB7 " + item.entered_at + " UTC"));
      }
      detail.replaceChildren(el("h2", row.name + " \xB7 \u5386\u53F2\u7248\u672C"), list);
      if (offset > 1) detail.append(button("\u4E0A\u4E00\u9875\u7248\u672C", () => history(base, row, offset - 1)));
      if (result.records.length === 30) detail.append(button("\u4E0B\u4E00\u9875\u7248\u672C", () => history(base, row, offset + 1)));
    });
  }
  function pickOpportunity(base, displayCycle) {
    const search = el("input");
    search.setAttribute("aria-label", "\u641C\u7D22\u5546\u673A\u540D\u79F0");
    search.maxLength = 200;
    const choices = el("div");
    let seq = 0;
    async function find(p = 1) {
      const id = ++seq;
      const result = await request("/opportunities?q=" + encodeURIComponent(search.value) + "&page=" + p);
      if (!active || id !== seq || displayCycle !== cycle) return;
      choices.replaceChildren();
      for (const item of result.data) {
        choices.append(button(item.name + "\uFF08" + item.id + "\uFF09", async () => {
          const previous = await request(base + "/history/" + item.id);
          if (active && displayCycle === cycle) editor(item.name, base + "/opportunities/" + item.id, previous.records[0], displayCycle);
        }));
      }
      if (!result.total) choices.append(el("p", "\u6CA1\u6709\u5339\u914D\u7684\u5546\u673A"));
      if (p > 1) choices.append(button("\u4E0A\u4E00\u9875\u5546\u673A", () => find(p - 1)));
      if (p * 30 < result.total) choices.append(button("\u4E0B\u4E00\u9875\u5546\u673A", () => find(p + 1)));
    }
    detail.replaceChildren(el("h2", "\u9009\u62E9\u8981\u586B\u62A5\u7684\u5546\u673A"), search, button("\u641C\u7D22", () => find()), choices);
    return find();
  }
  async function refresh() {
    const displayCycle = ++cycle;
    detail.replaceChildren();
    body.replaceChildren();
    if (!period.value) return;
    const base = "/months/" + period.value;
    const result = await request(base + "?page=" + page);
    if (!active || displayCycle !== cycle) return;
    const target = result.target;
    body.append(el("p", "\u6708\u76EE\u6807 " + (target ? "\xA5" + target.amount : "\u5F85\u767B\u8BB0") + "\u3000\u586B\u62A5\u9884\u6D4B \xA5" + result.forecast + (target ? "\u3000\u76EE\u6807\u51CF\u9884\u6D4B \xA5" + result.gap : "")));
    if (result.can_edit) body.append(button(
      target ? "\u4FEE\u8BA2\u6708\u76EE\u6807" : "\u767B\u8BB0\u6708\u76EE\u6807",
      () => editor("\u6708\u5EA6\u9500\u552E\u76EE\u6807", base + "/target", target, displayCycle)
    ));
    if (target) {
      body.append(button("\u76EE\u6807\u5386\u53F2", () => history(base, target)));
      if (result.can_edit) body.append(button("\u586B\u62A5\u5546\u673A\u9884\u6D4B", () => pickOpportunity(base, displayCycle)));
    }
    const list = el("ul");
    for (const row of result.records) {
      const line = el("li", row.name + "\u3000\xA5" + row.amount + "\u3000V" + row.version + "\u3000");
      if (result.can_edit) line.append(button("\u4FEE\u8BA2", () => editor(row.name, base + "/opportunities/" + row.opportunity_id, row, displayCycle)));
      line.append(button("\u5386\u53F2", () => history(base, row)));
      list.append(line);
    }
    body.append(list);
    if (page > 1) body.append(button("\u4E0A\u4E00\u9875\u9884\u6D4B", () => {
      page--;
      return refresh();
    }));
    if (page * 30 < result.total) body.append(button("\u4E0B\u4E00\u9875\u9884\u6D4B", () => {
      page++;
      return refresh();
    }));
  }
  period.onchange = () => {
    page = 1;
    run(refresh);
  };
  run(refresh);
  return () => {
    active = false;
    cycle++;
    root.replaceChildren();
  };
}
export {
  mount
};
