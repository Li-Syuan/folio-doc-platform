(() => {
  const $ = (id) => document.getElementById(id);
  const definition = JSON.parse($("initial").textContent);
  const fields = definition.fields;
  const types = {
    text: "單行文字",
    textarea: "多行文字",
    number: "數字",
    date: "日期",
    select: "下拉選單",
    multi: "多選框",
  };
  const values = new Map();
  let trialRevision = 0;
  $("trial").addEventListener("input", () => {
    trialRevision++;
    for (const f of fields) if (f.formula) values.delete(f);
    for (const el of $("trial").querySelectorAll("input[readonly]"))
      el.value = "";
  });
  let current = fields[0],
    moving,
    dirty = false;
  const choice = (f) => ["multi", "select"].includes(f.type);
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function message(text = "") {
    $("feedback").textContent = text;
    $("feedback").hidden = !text;
    if (text) $("feedback").scrollIntoView({ block: "nearest" });
  }
  function changed() {
    trialRevision++;
    for (const f of fields) if (f.formula) values.delete(f);
    dirty = true;
    $("verdict").textContent = "";
    message();
  }
  function validate() {
    const prior = new Map();
    for (const f of fields) {
      if (!f.label.trim()) return "請填寫所有欄位名稱";
      if (!/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(f.key) || prior.has(f.key))
        return f.label + " 的欄位代碼無效或重複";
      if (
        choice(f) &&
        (!f.options.length || new Set(f.options).size !== f.options.length)
      )
        return f.label + " 的選項不可空白或重複";
      if (f.when) {
        const parent = prior.get(f.when.key);
        if (
          !parent ||
          !choice(parent) ||
          !parent.options.includes(f.when.value)
        )
          return f.label + " 的顯示條件必須使用前面選單的有效選項";
      }
      prior.set(f.key, f);
    }
  }
  function visibility() {
    const shown = new Set();
    fields.forEach((f, i) => {
      const parent = f.when && fields.find((p) => p.key === f.when.key);
      const show =
        !f.when ||
        (shown.has(parent) &&
          (values.get(parent) || []).includes(f.when.value));
      $("trial").children[i].hidden = !show;
      if (show) shown.add(f);
    });
    $("trial-count").textContent =
      "顯示 " + shown.size + " / " + fields.length + " 欄";
    $("verdict").textContent = "";
    return shown;
  }
  function preview() {
    $("trial").replaceChildren();
    for (const f of fields) {
      const row = el("div", undefined, "trial-row");
      const title = el("div", f.label || "未命名欄位", "trial-label");
      if (f.required) title.append(el("b", " *"));
      if (f.formula) title.append(el("small", "　自動計算"));
      if (f.attachment) title.append(el("small", "　需附件"));
      row.append(title);
      const selected = values.get(f) || [];
      if (f.type === "multi") {
        for (const item of f.options) {
          const label = el("label", undefined, "check"),
            box = el("input");
          box.type = "checkbox";
          box.value = item;
          box.checked = selected.includes(item);
          box.onchange = () => {
            values.set(
              f,
              Array.from(row.querySelectorAll(":checked"), (x) => x.value),
            );
            visibility();
          };
          label.append(box, item);
          row.append(label);
        }
      } else {
        const input = el(
          choice(f) ? "select" : f.type === "textarea" ? "textarea" : "input",
        );
        input.setAttribute("aria-label", f.label);
        if (choice(f)) {
          input.add(new Option("請選擇", ""));
          f.options.forEach((x) => input.add(new Option(x, x)));
        } else if (input.tagName === "INPUT") {
          input.type = f.type || "text";
          if (f.type === "number") input.step = "any";
        }
        input.value = selected[0] || "";
        if (f.formula) input.readOnly = true;
        input.oninput = () => {
          values.set(f, [input.value]);
          visibility();
        };
        row.append(input);
      }
      $("trial").append(row);
    }
    visibility();
  }
  function move(f, index) {
    const from = fields.indexOf(f);
    if (from < 0 || index < 0 || index >= fields.length || from === index)
      return;
    fields.splice(from, 1);
    fields.splice(index, 0, f);
    const error = validate();
    if (error) {
      fields.splice(index, 1);
      fields.splice(from, 0, f);
      return message(error);
    }
    current = f;
    changed();
    render();
  }
  function outline() {
    $("outline").replaceChildren();
    fields.forEach((f, i) => {
      const button = el("button", undefined, "field-tab");
      button.setAttribute("aria-pressed", String(current === f));
      button.append(
        el("span", "⠿"),
        el("span", (f.label || "未命名") + (f.required ? " *" : "")),
        el("small", f.when ? "連動" : String(i + 1).padStart(2, "0")),
      );
      button.draggable = true;
      button.onclick = () => {
        current = f;
        outline();
        inspect();
      };
      button.ondragstart = (e) => {
        moving = f;
        e.dataTransfer.setData("text/plain", f.key);
      };
      button.ondragend = () => {
        moving = null;
      };
      button.ondragover = (e) => {
        if (moving) {
          e.preventDefault();
          button.classList.add("over");
        }
      };
      button.ondragleave = () => button.classList.remove("over");
      button.ondrop = (e) => {
        e.preventDefault();
        button.classList.remove("over");
        move(moving, i);
        moving = null;
      };
      $("outline").append(button);
    });
    $("up").disabled = current === fields[0];
    $("down").disabled = current === fields[fields.length - 1];
    $("remove").disabled = fields.length === 1;
    $("count").textContent = fields.length + " / 100";
  }
  function inspect() {
    $("label").value = current.label;
    $("key").value = current.key;
    $("type").value = current.type || "text";
    $("formula-box").hidden = current.type !== "number";
    $("formula").value = current.formula || "";
    $("insert-ref").replaceChildren(new Option("插入前面的數字欄位", ""));
    for (const f of fields.slice(0, fields.indexOf(current)))
      if (f.type === "number")
        $("insert-ref").add(new Option(f.label + " · " + f.key, f.key));
    $("choices").hidden = !choice(current);
    $("options").value = (current.options || []).join("\n");
    $("required").checked = !!current.required;
    $("attachment").checked = !!current.attachment;
    const parents = fields.slice(0, fields.indexOf(current)).filter(choice);
    $("depends").replaceChildren(new Option("一律顯示", ""));
    parents.forEach((f) => $("depends").add(new Option(f.label, f.key)));
    $("trigger").hidden = !current.when;
    if (current.when) {
      $("depends").value = current.when.key;
      const parent = parents.find((f) => f.key === current.when.key);
      $("match").replaceChildren(new Option("請選擇", ""));
      parent?.options.forEach((x) => $("match").add(new Option(x, x)));
      $("match").value = current.when.value;
    }
  }
  function render() {
    outline();
    preview();
    inspect();
    flow.render();
  }
  const dependents = () => fields.filter((f) => f.when?.key === current.key);
  for (const [type, name] of Object.entries(types)) {
    $("type").add(new Option(name, type));
    const button = el("button", "＋ " + name, "button");
    button.onclick = () => {
      if (fields.length >= 100) return message("每份表單最多 100 欄");
      current = {
        key: "f" + crypto.randomUUID().replaceAll("-", "").slice(0, 12),
        label: name,
        type,
      };
      if (choice(current)) current.options = ["選項一", "選項二"];
      fields.push(current);
      changed();
      render();
      $("label").select();
    };
    $("palette").append(button);
  }
  $("up").onclick = () => move(current, fields.indexOf(current) - 1);
  $("down").onclick = () => move(current, fields.indexOf(current) + 1);
  $("remove").onclick = () => {
    if (dependents().length) return message("請先解除其他欄位對此欄的顯示條件");
    if (
      fields.length === 1 ||
      !confirm("移除「" + current.label + "」？舊版單據將維持原樣。")
    )
      return;
    const i = fields.indexOf(current);
    values.delete(current);
    fields.splice(i, 1);
    current = fields[i] || fields[i - 1];
    changed();
    render();
  };
  $("label").oninput = (e) => {
    current.label = e.target.value;
    changed();
    outline();
    preview();
    flow.render();
  };
  $("key").onchange = (e) => {
    const key = e.target.value.trim();
    if (
      !/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(key) ||
      fields.some((f) => f !== current && f.key === key)
    ) {
      e.target.value = current.key;
      return message("代碼不可重複，請以英文開頭，只使用英數或底線。");
    }
    dependents().forEach((f) => (f.when.key = key));
    flow.rename(current.key, key);
    current.key = key;
    changed();
    render();
  };
  for (const key of ["required", "attachment"])
    $(key).onchange = (e) => {
      current[key] = e.target.checked;
      changed();
      render();
    };
  $("type").onchange = (e) => {
    if (dependents().length && !choice({ type: e.target.value })) {
      inspect();
      return message("請先解除其他欄位對此欄的顯示條件");
    }
    current.type = e.target.value;
    if (current.type !== "number") delete current.formula;
    if (choice(current)) current.options ||= ["選項一", "選項二"];
    else delete current.options;
    values.delete(current);
    changed();
    render();
  };
  $("options").oninput = (e) => {
    current.options = e.target.value
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    values.delete(current);
    changed();
    preview();
    const error = validate();
    if (error) message(error);
  };
  $("depends").onchange = (e) => {
    if (e.target.value) current.when = { key: e.target.value, value: "" };
    else delete current.when;
    changed();
    render();
  };
  $("match").onchange = (e) => {
    current.when.value = e.target.value;
    changed();
    preview();
  };
  $("reset-preview").onclick = () => {
    trialRevision++;
    values.clear();
    preview();
  };
  $("check").onclick = () => {
    const active = Array.from(visibility());
    const missing = active.filter(
      (f) => f.required && !values.get(f)?.some((x) => x.trim()),
    );
    $("verdict").textContent =
      validate() ||
      (missing.length
        ? "待填寫　" + missing.map((f) => f.label).join("、")
        : "必填欄位已完成") +
        (active.some((f) => f.attachment) ? "。正式送審時須有附件。" : "");
  };
  $("form-name").oninput = () => changed();
  if ($("history"))
    $("history").onchange = (e) => location.assign(e.target.value);
  window.addEventListener("beforeunload", (e) => {
    if (dirty) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
  $("publish").onsubmit = async (e) => {
    e.preventDefault();
    const error = validate();
    if (error) return message(error);
    const data = new FormData(e.target);
    data.set("definition", JSON.stringify(definition));
    const button = document.querySelector('[form="publish"]');
    button.disabled = true;
    try {
      const res = await fetch(location.pathname, {
        method: "POST",
        body: data,
      });
      if (res.ok && res.redirected && new URL(res.url).pathname === "/forms/") {
        dirty = false;
        location.assign(res.url);
        return;
      }
      message((await res.json()).error);
    } catch {
      message("無法確認發布結果，請檢查連線與登入狀態，並核對工作台版本。");
    } finally {
      button.disabled = false;
    }
  };
  const flow = setupFlow(definition, changed);
  $("publish-bottom").onclick = () => $("publish").requestSubmit();
  $("formula").oninput = () => {
    if ($("formula").value.trim()) current.formula = $("formula").value.trim();
    else delete current.formula;
    values.delete(current);
    changed();
    preview();
    flow.render();
  };
  $("insert-ref").onchange = (e) => {
    if (!e.target.value) return;
    const box = $("formula");
    box.setRangeText(
      e.target.value,
      box.selectionStart,
      box.selectionEnd,
      "end",
    );
    box.oninput();
    box.focus();
    e.target.value = "";
  };
  $("simulate").onclick = async () => {
    const requested = ++trialRevision;
    const data = Object.fromEntries(
      fields.map((f) => [f.key, (values.get(f) || []).join("\n")]),
    );
    try {
      const response = await fetch("/forms/simulate/", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": document.querySelector(
            "#publish input[name=csrfmiddlewaretoken]",
          ).value,
        },
        body: JSON.stringify({
          definition,
          values: data,
          department: $("trial-unit").value,
        }),
      });
      const result = await response.json();
      if (requested !== trialRevision) return;
      for (const f of fields)
        if (f.formula) values.set(f, [result.calculated?.[f.key] || ""]);
      preview();
      $("verdict").textContent = result.error || result.message;
    } catch {
      $("verdict").textContent = "試算失敗，請確認連線或登入狀態";
    }
  };
  render();
})();
