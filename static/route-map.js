function moveStage(stages, source, target) {
  if (
    !Number.isInteger(source) ||
    !Number.isInteger(target) ||
    source < 0 ||
    target < 0 ||
    source >= stages.length ||
    target >= stages.length ||
    source === target
  )
    return false;
  const [stage] = stages.splice(source, 1);
  stages.splice(target, 0, stage);
  return true;
}

function routeMap(stages, people, fields, moved) {
  const area = document.getElementById("route-map");
  const text = (tag, label, cls = "") => {
    const el = document.createElement(tag);
    el.textContent = label;
    el.className = cls;
    return el;
  };
  const operators = { eq: "＝", ne: "≠", gt: ">", ge: "≥", lt: "<", le: "≤" };
  const names = new Map(people.map((u) => [u.id, u.username]));
  const titles = new Map(fields.map((f) => [f.key, f.label]));

  area.replaceChildren(text("span", "開單", "route-start"));
  stages.forEach((stage, index) => {
    const group = text("div", "", "route-group");
    const card = text("button", "", "route-node");
    card.type = "button";
    card.dataset.stage = index;
    card.style.touchAction = "none";
    card.style.userSelect = "none";
    card.append(
      text("small", "關卡 " + (index + 1)),
      text("strong", stage.name || "未命名"),
    );
    const reviewers = stage.reviewers.map(
      (id) => names.get(id) || "停用帳號 #" + id,
    );
    if (stage.manager)
      reviewers.unshift(stage.manager === "parent" ? "上級主管" : "部門主管");
    card.append(text("span", reviewers.length > 1 ? "平行會簽" : "簽核"));
    for (const person of reviewers) card.append(text("b", person));
    if (!reviewers.length) card.append(text("em", "待指定"));
    if (stage.minutes) card.append(text("small", stage.minutes + " 分鐘"));
    card.onclick = () => {
      const input = document
        .getElementById("stages")
        .children[index].querySelector("input");
      input.focus();
      input.scrollIntoView({ block: "center" });
    };
    let start = null;
    let hover = null;
    const target = (event) =>
      document
        .elementFromPoint(event.clientX, event.clientY)
        ?.closest("[data-stage]");
    function clear() {
      hover?.classList.remove("route-over");
      hover = null;
      start = null;
    }
    card.onpointerdown = (event) => {
      if (!event.isPrimary || event.button !== 0) return;
      start = [event.clientX, event.clientY];
      card.setPointerCapture(event.pointerId);
    };
    card.onpointermove = (event) => {
      if (!start || !event.isPrimary) return;
      hover?.classList.remove("route-over");
      hover = target(event);
      if (hover && hover !== card) hover.classList.add("route-over");
    };
    card.onpointerup = (event) => {
      if (!start || !event.isPrimary) return;
      const to = target(event);
      const distance = Math.hypot(
        event.clientX - start[0],
        event.clientY - start[1],
      );
      clear();
      if (
        distance >= 5 &&
        to &&
        area.contains(to) &&
        moveStage(stages, index, Number(to.dataset.stage))
      )
        moved();
    };
    card.onlostpointercapture = clear;
    card.onpointercancel = clear;
    if (stage.when) {
      const { key, op, value } = stage.when;
      group.append(
        text(
          "span",
          (titles.get(key) || key) + " " + operators[op] + " " + value,
          "route-condition",
        ),
      );
    }
    group.append(card);
    if (stage.when)
      group.append(text("span", "不符合 → 略過此關", "route-bypass"));
    area.append(text("span", "→"), group);
  });
  if (!stages.length) area.append(text("span", "→ 開單時指定 →"));
  else area.append(text("span", "→"));
  area.append(text("span", "完成", "route-start"));
}
if (typeof module !== "undefined") module.exports = { moveStage };
