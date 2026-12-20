(() => {
  const box = document.getElementById("task-list");
  const alert = document.getElementById("sign-alert");
  async function refresh() {
    try {
      const response = await fetch("/forms/tasks/", { cache: "no-store" });
      if (!response.ok) throw Error();
      const { tasks } = await response.json();
      const late = tasks.filter((t) => t.overdue);
      alert.hidden = tasks.length === 0;
      alert.textContent = late.length
        ? "逾期 " +
          late.length +
          " 件 · 已催簽 " +
          late.reduce((n, t) => n + t.reminders, 0) +
          " 次"
        : "待簽 " + tasks.length + " 件";
      if (!box) return;
      const rows = tasks.map((task) => {
        const row = document.createElement("a");
        row.href = task.url;
        row.className = task.overdue ? "task-row overdue" : "task-row";
        const title = document.createElement("strong"),
          detail = document.createElement("span");
        title.textContent = task.title + " · " + task.stage;
        detail.textContent =
          "簽核人 " +
          task.principal +
          (task.due
            ? " · " + (task.overdue ? "已逾期 " : "期限 ") + task.due
            : "") +
          (task.reminders ? " · 催簽 " + task.reminders + " 次" : "");
        row.append(title, detail);
        return row;
      });
      box.replaceChildren(...rows);
      if (!tasks.length) box.textContent = "目前沒有待簽單據。";
    } catch {
      alert.hidden = true;
      if (box) box.textContent = "無法更新待辦，請重新整理頁面。";
    }
  }
  refresh();
  setInterval(refresh, 30000);
})();
