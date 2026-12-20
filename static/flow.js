function setupFlow(definition, changed) {
  const $ = (id) => document.getElementById(id);
  const { fields } = definition,
    stages = (definition.stages ||= []);
  const sources = JSON.parse($("source-data").textContent);
  const staff = JSON.parse($("staff-data").textContent);
  const node = (tag, text = "", cls = "") => {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = cls;
    return el;
  };
  function button(text, action) {
    const el = node("button", text, "button");
    el.type = "button";
    el.onclick = () => {
      action();
      changed();
      render();
    };
    return el;
  }
  function select(options, value, action) {
    const el = node("select");
    for (const [k, label] of options) el.add(new Option(label, k));
    if (value && !options.some(([k]) => k === value))
      el.add(new Option("原欄位已移除，請重選", value));
    el.value = value;
    el.onchange = () => {
      action(el.value);
      changed();
      render();
    };
    return el;
  }
  function label(text, input) {
    const el = node("label", text);
    el.append(input);
    return el;
  }
  function input(obj, key, type = "text") {
    const el = node("input");
    el.type = type;
    el.value = obj[key] ?? "";
    if (type === "number") {
      el.min = 0;
      el.max = 525600;
    }
    el.oninput = () => {
      obj[key] = type === "number" ? Number(el.value) : el.value;
      graph();
      changed();
    };
    return el;
  }
  const origin = $("origin");
  origin.add(new Option("不帶入", ""));
  for (const item of sources) origin.add(new Option(item.title, item.id));
  origin.value = definition.lookup?.template || "";
  origin.onchange = () => {
    if (origin.value)
      definition.lookup = {
        template: origin.value,
        pairs: [{ from: "", to: "" }],
      };
    else delete definition.lookup;
    changed();
    render();
  };
  $("add-pair").onclick = () => {
    definition.lookup.pairs.push({ from: "", to: "" });
    changed();
    render();
  };
  $("add-stage").onclick = () => {
    stages.push({
      name: "第 " + (stages.length + 1) + " 關",
      minutes: 1440,
      repeat: 1440,
      reviewers: [],
    });
    changed();
    render();
    $("stages").lastElementChild.querySelector("input").select();
  };
  function options(list) {
    return [
      ["", "選擇欄位"],
      ...list.map((f) => [f.key, f.label + " · " + f.key]),
    ];
  }
  function graph() {
    routeMap(stages, staff, fields, () => {
      changed();
      render();
    });
  }
  $("trial-unit").onchange = changed;
  function render() {
    graph();
    const area = $("stages");
    area.replaceChildren();
    if (!stages.length)
      area.append(
        node("p", "目前由開單者選擇簽核人，依序簽核。", "flow-empty"),
      );
    stages.forEach((s, i) => {
      const card = node("article", "", "flow-step");
      const top = node("div", "", "studio-top");
      const move = (n) => {
        moveStage(stages, i, i + n);
      };
      top.append(
        node("strong", "關卡 " + (i + 1)),
        node(
          "span",
          s.reviewers.length + Number(!!s.manager) > 1
            ? "平行會簽 · " + (s.reviewers.length + Number(!!s.manager)) + " 人"
            : "指定簽核人",
          "flow-pill",
        ),
      );
      if (i) top.append(button("↑ 上移", () => move(-1)));
      if (i < stages.length - 1) top.append(button("↓ 下移", () => move(1)));
      top.append(button("移除關卡", () => stages.splice(i, 1)));
      const grid = node("div", "", "flow-grid");
      grid.append(
        label("關卡名稱", input(s, "name")),
        label("期限（分鐘，0 不催簽）", input(s, "minutes", "number")),
        label("重催間隔（分鐘，0 僅一次）", input(s, "repeat", "number")),
      );
      const cond = node("div", "", "flow-grid");
      cond.append(
        label(
          "執行條件",
          select(
            [["", "每張單都執行"], ...options(fields).slice(1)],
            s.when?.key || "",
            (key) => {
              if (key) s.when = { key, op: "eq", value: "" };
              else delete s.when;
            },
          ),
        ),
      );
      if (s.when) {
        const f = fields.find((f) => f.key === s.when.key);
        const ops = [
          ["eq", f?.type === "multi" ? "包含" : "等於"],
          ["ne", f?.type === "multi" ? "不包含" : "不等於"],
        ];
        if (f?.type === "number")
          ops.push(
            ["gt", "大於"],
            ["ge", "大於等於"],
            ["lt", "小於"],
            ["le", "小於等於"],
          );
        cond.append(
          label(
            "比較方式",
            select(ops, s.when.op, (v) => (s.when.op = v)),
          ),
          label(
            "條件值",
            f?.options
              ? select(
                  [["", "選擇項目"], ...f.options.map((x) => [x, x])],
                  s.when.value,
                  (v) => (s.when.value = v),
                )
              : input(s.when, "value"),
          ),
        );
      }
      grid.append(
        label(
          "自動加入主管",
          select(
            [
              ["", "不加入"],
              ["unit", "本部門主管"],
              ["parent", "上級部門主管"],
            ],
            s.manager || "",
            (value) => {
              s.manager = value;
            },
          ),
        ),
      );
      const choices = node("div", "", "reviewer-options");
      for (const u of staff) {
        const box = node("input");
        box.type = "checkbox";
        box.checked = s.reviewers.includes(u.id);
        box.onchange = () => {
          s.reviewers = box.checked
            ? [...s.reviewers, u.id]
            : s.reviewers.filter((id) => id !== u.id);
          changed();
          render();
        };
        const row = node("label", "", "check");
        row.append(box, u.username);
        choices.append(row);
      }
      for (const id of s.reviewers.filter(
        (id) => !staff.some((u) => u.id === id),
      ))
        choices.append(
          button(
            "移除停用帳號 #" + id,
            () => (s.reviewers = s.reviewers.filter((x) => x !== id)),
          ),
        );
      card.append(top, grid, cond, node("strong", "簽核人"), choices);
      area.append(card);
    });
    const mapping = definition.lookup;
    $("add-pair").hidden = !mapping;
    $("pairs").replaceChildren();
    if (!mapping) return;
    const source = sources.find((t) => t.id === mapping.template);
    mapping.pairs.forEach((pair, i) => {
      const row = node("div", "", "flow-grid");
      row.append(
        label(
          "來源欄位",
          select(
            options(source?.fields || []),
            pair.from,
            (v) => (pair.from = v),
          ),
        ),
        label(
          "目標欄位",
          select(
            options(fields.filter((f) => !f.formula)),
            pair.to,
            (v) => (pair.to = v),
          ),
        ),
        button("移除對應", () => mapping.pairs.splice(i, 1)),
      );
      $("pairs").append(row);
    });
  }
  function rename(before, after) {
    for (const s of stages) if (s.when?.key === before) s.when.key = after;
    for (const p of definition.lookup?.pairs || [])
      if (p.to === before) p.to = after;
    for (const f of fields)
      if (f.formula)
        f.formula = f.formula.replace(
          new RegExp("\\b" + before + "\\b", "g"),
          after,
        );
  }
  return { render, rename };
}
