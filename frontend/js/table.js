// Tabulator with our defaults. Returns a promise that resolves once built.
export function makeTable(el, options) {
  // Treat widths as minimums so columns share spare space instead of truncating headers.
  if (options.columns) {
    options.columns = options.columns.map((c) => {
      if (c.width == null) return c;
      const { width, ...rest } = c;
      return { minWidth: width, widthGrow: 1, ...rest };
    });
  }
  return new Promise((resolve) => {
    const t = new window.Tabulator(el, {
      layout: "fitColumns",
      placeholder: "No rows match these filters.",
      columnHeaderSortMulti: false,
      headerSortClickElement: "header",
      ...options,
    });
    t.on("tableBuilt", () => resolve(t));
  });
}

export const numCol = (title, field, formatter, extra = {}) => ({
  title, field, hozAlign: "right", headerHozAlign: "right", cssClass: "num",
  formatter: formatter ? (c) => formatter(c.getValue(), c.getRow().getData()) : undefined, ...extra,
});
export const htmlCol = (title, field, render, extra = {}) => ({
  title, field, formatter: (c) => render(c.getValue(), c.getRow().getData()), ...extra,
});

// Keyboard: make rows focusable and open on Enter.
export function keyboardRows(table, onOpen) {
  const apply = () => table.getRows("active").forEach((row) => {
    const el = row.getElement();
    if (el.tabIndex !== 0) {
      el.tabIndex = 0;
      el.classList.add("is-clickable");
      el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(row.getData(), row); } });
    }
  });
  table.on("renderComplete", apply);
  table.on("dataProcessed", apply);
  table.on("rowClick", (e, row) => onOpen(row.getData(), row));
  apply();
}
