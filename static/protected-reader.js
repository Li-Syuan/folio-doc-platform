(() => {
  const $ = (id) => document.getElementById(id);
  const reader = $("reader"),
    choice = $("file-choice"),
    image = $("sheet");
  if (!reader) return;
  for (const event of ["copy", "cut", "contextmenu", "dragstart"])
    reader.addEventListener(event, (e) => e.preventDefault());
  document.addEventListener("keydown", (e) => {
    if (
      (e.ctrlKey || e.metaKey) &&
      (["p", "s"].includes(e.key.toLowerCase()) ||
        (reader.contains(e.target) && ["c", "x"].includes(e.key.toLowerCase())))
    )
      e.preventDefault();
  });
  let page = 1,
    pages = 0,
    zoom = 100,
    serial = 0;
  function scale(value) {
    zoom = Math.max(50, Math.min(300, value));
    image.style.width = zoom + "%";
    $("fit").textContent = zoom + "%";
    $("plus").disabled = zoom >= 300;
    $("minus").disabled = zoom <= 50;
  }
  function show(message) {
    image.hidden = true;
    $("reader-status").textContent = message;
    $("retry").hidden = false;
  }
  function display() {
    $("prev").disabled = page <= 1;
    $("next").disabled = page >= pages;
    $("page-number").textContent = pages ? page + " / " + pages : "—";
    if (!pages) return;
    $("viewport").scrollTo(0, 0);
    image.hidden = true;
    $("reader-status").textContent = "載入中…";
    $("retry").hidden = true;
    image.src = choice.selectedOptions[0].dataset.first.replace(
      /1\/$/,
      page + "/",
    );
  }
  image.onload = () => {
    if (pages) {
      image.hidden = false;
      $("reader-status").textContent = "";
    }
  };
  image.onerror = () => show("無法讀取此頁，請確認閱讀權限。");
  async function load() {
    const request = ++serial;
    pages = 0;
    page = 1;
    scale(100);
    display();
    image.hidden = true;
    image.removeAttribute("src");
    $("retry").hidden = true;
    $("reader-status").textContent = "正在檢查附件…";
    try {
      const res = await fetch(choice.value + "?info=1", { cache: "no-store" });
      const info = await res.json();
      if (request !== serial) return;
      if (!res.ok) throw Error();
      if (info.status !== "ready" || !info.pages)
        return show(
          info.status === "pending"
            ? "正在轉換，請稍後重試。"
            : "附件無法轉換。",
        );
      pages = info.pages;
      display();
    } catch {
      if (request === serial) show("無法讀取附件，請確認登入及存取權限。");
    }
  }
  $("prev").onclick = () => {
    page--;
    display();
  };
  $("next").onclick = () => {
    page++;
    display();
  };
  $("plus").onclick = () => scale(zoom + 25);
  $("minus").onclick = () => scale(zoom - 25);
  $("fit").onclick = () => scale(100);
  choice.onchange = $("retry").onclick = load;
  load();
})();
