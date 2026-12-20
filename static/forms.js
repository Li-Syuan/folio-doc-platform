(() => {
  const root = document.getElementById("form-workspace");
  if (!root) return;
  const csrf = document.querySelector("#form-csrf input").value,
    base = root.dataset.base,
    notice = document.getElementById("form-notice");
  const client = crypto.randomUUID(),
    leases = new Map(),
    drafts = new Set(),
    labels = {
      draft: "填寫中",
      review: "簽核中",
      approved: "已核准",
      rejected: "已退回",
      pending: "待簽核",
    };
  function read(input) {
    if (input.tagName !== "FIELDSET") return input.value;
    return Array.from(input.querySelectorAll(":checked"), (b) => b.value).join(
      "\n",
    );
  }
  function write(input, value) {
    if (input.tagName !== "FIELDSET") {
      input.value = value;
      return;
    }
    const checked = value.split("\n");
    for (const box of input.querySelectorAll("input"))
      box.checked = checked.includes(box.value);
  }
  let requestId = 0;
  let task = null;
  let revision = 0,
    lastActivity = Date.now(),
    lastRenew = 0;
  async function post(path, body) {
    const r = await fetch(base + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    });
    let d;
    try {
      d = await r.json();
    } catch {
      throw Error("登入失效或服務維護中，請保留修改內容。");
    }
    if (!r.ok) throw Error(d.error || "操作失敗");
    return d;
  }
  function setEditing(section, on) {
    section.querySelector(".cell-value").disabled = !on;
    section.querySelector(".cell-save").hidden = !on;
    section.querySelector(".cell-release").hidden = !on;
    section.querySelector(".cell-acquire").hidden = on;
  }
  function disconnected(key) {
    const section = root.querySelector(`[data-key="${key}"]`);
    leases.delete(key);
    drafts.add(key);
    setEditing(section, false);
    section.querySelector(".cell-release").hidden = false;
  }
  async function refresh() {
    const id = ++requestId;
    try {
      const r = await fetch(base + "state/", { cache: "no-store" });
      if (!r.ok) throw Error("無法取得最新單據狀態");
      const d = await r.json();
      if (id !== requestId) return;
      // The attachment list is server-rendered. Never sign a newer revision
      // while another participant's newly added files are absent from the page.
      const files = document.getElementById("file-choice");
      const staleFiles = d.attachment_count !== (files?.options?.length ?? 0);
      if (staleFiles)
        notice.textContent =
          "附件已更新，請先儲存編輯中的欄位，重新整理並核對附件後再簽核。";
      for (const button of document.querySelectorAll(".workflow-action")) {
        const action = button.dataset.action;
        button.disabled = staleFiles || leases.size > 0 || drafts.size > 0;
        button.hidden =
          action === "submit"
            ? !d.can_edit || d.status === "review"
            : action === "reopen"
              ? d.status === "draft"
              : !d.can_decide;
      }
      document.getElementById("decision-note").disabled = !d.can_decide;
      const upload = document.getElementById("upload-file");
      if (upload) upload.hidden = !d.can_edit;
      revision = d.revision;
      task = d.task;
      document.getElementById("form-revision").textContent = "v" + revision;
      document.getElementById("form-state").textContent = labels[d.status];
      for (const c of d.cells) {
        const el = root.querySelector(`[data-key="${c.key}"]`);
        if (!el) continue;
        el.hidden = !c.visible && !drafts.has(c.key) && !leases.has(c.key);
        const local = leases.get(c.key);
        if (!local && !drafts.has(c.key))
          write(el.querySelector(".cell-value"), c.value);
        el.querySelector(".cell-acquire").disabled = !c.can_edit || !!c.holder;
        el.querySelector(".cell-state").textContent = c.holder
          ? "● " + c.holder + " 編輯中"
          : (c.can_edit ? "可編輯" : "唯讀") + " · v" + c.revision;
      }
      const list = document.getElementById("approval-steps");
      list.replaceChildren();
      for (const a of d.approvals) {
        const p = document.createElement("p");
        if (a.active) p.className = "active-stage";
        p.textContent =
          `第 ${a.stage} 關　${a.name || ""} · ${a.reviewer} · ${labels[a.status] || a.status}` +
          (a.actor && a.actor !== a.reviewer ? " · " + a.actor + " 代簽" : "") +
          (a.id === task ? " · 輪到你簽核" : "") +
          (a.active && a.due
            ? " · 期限 " + new Date(a.due).toLocaleString("zh-TW")
            : "") +
          (a.reminders ? " · 催簽 " + a.reminders + " 次" : "") +
          (a.revision ? " · v" + a.revision : "");
        list.append(p);
      }
    } catch (e) {
      notice.textContent = e.message;
    }
  }
  for (const section of root.querySelectorAll(".form-cell")) {
    const key = section.dataset.key,
      input = section.querySelector(".cell-value");
    input.addEventListener("input", () => (lastActivity = Date.now()));
    section.querySelector(".cell-acquire").onclick = async () => {
      try {
        const d = await post("cells/" + key + "/", {
          action: "acquire",
          client,
        });
        if (
          drafts.has(key) &&
          read(input) !== d.value &&
          !confirm(
            "重新取得編輯權成功。是否以畫面保留的文字繼續編輯？取消會載入伺服器最新值。",
          )
        )
          write(input, d.value);
        else if (!drafts.has(key)) write(input, d.value);
        drafts.delete(key);
        leases.set(key, { token: d.token, revision: d.revision });
        setEditing(section, true);
        lastActivity = Date.now();
        input.focus();
        await refresh();
      } catch (e) {
        notice.textContent = e.message;
      }
    };
    section.querySelector(".cell-save").onclick = async () => {
      try {
        if (!input.checkValidity()) {
          input.reportValidity();
          return;
        }
        await post("cells/" + key + "/", {
          action: "save",
          client,
          ...leases.get(key),
          value: read(input),
        });
        leases.delete(key);
        setEditing(section, false);
        notice.textContent = "此格已儲存，修改已記錄。";
        await refresh();
      } catch (e) {
        notice.textContent = e.message + "；目前輸入仍保留在此格。";
      }
    };
    section.querySelector(".cell-release").onclick = async () => {
      if (!confirm("取消本次未儲存修改並釋放此格？")) return;
      try {
        await post("cells/" + key + "/", {
          action: "release",
          client,
          ...leases.get(key),
        });
      } catch (e) {
        notice.textContent = e.message;
      }
      leases.delete(key);
      drafts.delete(key);
      setEditing(section, false);
      await refresh();
    };
  }
  for (const b of document.querySelectorAll(".workflow-action"))
    b.onclick = async () => {
      try {
        await post("transition/", {
          action: b.dataset.action,
          task,
          revision,
          note: document.getElementById("decision-note").value,
        });
        notice.textContent = "流程已更新。";
        await refresh();
      } catch (e) {
        notice.textContent = e.message;
      }
    };
  const drop = document.getElementById("drop-cells");
  if (drop)
    drop.onclick = async () => {
      if (!confirm("釋放此成員的欄位鎖？未儲存內容將不能直接送出。")) return;
      try {
        await post("drop/", {
          user: document.getElementById("lock-target").value,
        });
        await refresh();
      } catch (e) {
        notice.textContent = e.message;
      }
    };
  const assign = document.getElementById("assign-cell");
  if (assign)
    assign.onclick = async () => {
      try {
        await post("assign/", {
          user: document.getElementById("lock-target").value,
          field: document.getElementById("assign-field").value,
        });
        notice.textContent = "欄位編輯權已更新。";
        await refresh();
      } catch (e) {
        notice.textContent = e.message;
      }
    };
  setInterval(async () => {
    if (!leases.size) return;
    const idle = Date.now() - lastActivity;
    if (idle > 28 * 60000)
      notice.textContent =
        "閒置提醒：" +
        Math.max(0, Math.ceil((30 * 60000 - idle) / 1000)) +
        " 秒後結束編輯，請先儲存。";
    for (const [key, lease] of leases) {
      try {
        await post("cells/" + key + "/", {
          action: idle >= 30 * 60000 ? "release" : "renew",
          activity: lastActivity > lastRenew,
          client,
          ...lease,
        });
        if (idle >= 30 * 60000) {
          disconnected(key);
          notice.textContent =
            "因閒置結束編輯；未儲存文字仍留在畫面，請先保留。";
        }
      } catch (e) {
        disconnected(key);
        notice.textContent =
          e.message + "；未儲存文字已保留，請重新取得編輯權。";
      }
    }
    lastRenew = Date.now();
  }, 30000);
  window.addEventListener("beforeunload", (e) => {
    if (leases.size || drafts.size) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
  refresh();
  setInterval(refresh, 4000);
})();
