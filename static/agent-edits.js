(() => {
  const add = document.querySelector("#add-file");
  if (!add) return;
  const list = document.querySelector("#file-edits");
  const limit = Number(add.form.dataset.limit);
  const blank = list.firstElementChild.cloneNode(true);
  function sync() {
    const fields = [...list.children];
    const chosen = new Set(fields.map(f => f.querySelector("select").value));
    fields.forEach((field, i) => {
      field.querySelector("legend").textContent = "檔案 " + (i + 1);
      field.querySelector("[data-remove]").hidden = fields.length === 1;
      field.querySelector("[name=before]").required = fields.length > 1;
      const select = field.querySelector("select");
      for (const opt of select.options) {
        opt.disabled = Boolean(opt.value && opt.value !== select.value && chosen.has(opt.value));
      }
    });
    add.disabled = fields.length >= limit || fields.length >= blank.querySelector("select").options.length - 1;
  }
  add.addEventListener("click", () => {
    const field = blank.cloneNode(true);
    list.appendChild(field);
    sync();
    field.querySelector("select").focus();
  });
  list.addEventListener("click", e => {
    if (e.target.matches("[data-remove]") && list.children.length > 1) {
      e.target.closest("fieldset").remove();
      sync();
    }
  });
  list.addEventListener("change", sync);
  sync();
})();
